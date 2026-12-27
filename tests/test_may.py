"""What one person or agent may do, in words, and through what (ADR 0028 decisions 12 and 16)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.concierge import own
from mvd.core import may
from mvd.core.actions import Risk
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.packages import BY_NAME, LEVELS, OWN, Packages, Part
from mvd.core.permissions import Mode

READ, WRITE = "tasks.task.read", "tasks.task.create"
WORK = ("create", "update", "move", "close", "comment")


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    yield built
    built.store.close()


def _admin(core: Core) -> Principal:
    who = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    for action in ("core.token.issue", "core.grant.manage", "core.role.manage"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    core.permissions.grant(who, by=who, bootstrap=True, pattern="security.secret.read")
    return who


def _lines(core: Core, who: Principal) -> dict[tuple[str, str | None], dict[str, Any]]:
    [one] = may.overview(core, who)["may"]
    return {(line["part"], line["place"]): line for line in one["lines"]}


def test_every_action_is_in_exactly_one_place(core: Core) -> None:
    """A new action does not slip in unseen: it needs a place, and a risky one is by name."""
    packages = Packages.collect(core.domains)
    assert set(packages.where) == {a.name for a in core.actions}
    for action in core.actions:
        kind = packages.where[action.name][1]
        if action.risk is Risk.RISKY or action.person_decides:
            assert kind == BY_NAME, action.name
        if kind == LEVELS[0] and action.name.split(".")[0] != "communication":
            assert action.risk is Risk.READ, action.name
    for part in packages.parts:
        for lang in ("en", "nl"):
            assert translate(f"rights.part.{part}", lang) != f"rights.part.{part}"


def test_an_action_in_two_places_is_refused() -> None:
    twice: Any = [
        SimpleNamespace(packages=(Part("a", look=("x.y.z",)), Part("b", work=("x.y.z",))))
    ]
    with pytest.raises(ValueError, match="two places"):
        Packages.collect(twice)


def test_a_level_takes_everything_before_it() -> None:
    domain: Any = SimpleNamespace(
        packages=(Part("a", look=("r",), work=("w1", "w2"), by_name=("b",)), Part("o", own=("s",)))
    )
    packages = Packages.collect([domain])
    assert packages.level("a", []) is None
    assert packages.level("a", ["w1", "w2"]) is None
    assert packages.level("a", ["r", "w1"]) == "look"
    assert packages.level("a", ["r", "w1", "w2"]) == "work"
    # There is no third level here, and what goes by name never makes one.
    assert packages.level("a", ["r", "w1", "w2", "b"]) == "work"
    assert packages.level("o", ["s"]) is None
    assert packages.where["s"] == ("o", OWN)


def test_the_page_says_what_and_through_what(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("does-the-tasks", by=admin)
    for verb in ("read", *WORK):
        core.permissions.grant_holder(role.holder, by=admin, pattern=f"tasks.task.{verb}")
    core.permissions.grant_holder(
        role.holder, by=admin, pattern="security.secret.read", scope="secret:a", mode=Mode.APPROVE
    )
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    lines = _lines(core, agent)
    assert set(lines) == {("tasks", None), ("vault", "secret:a")}
    tasks, vault = lines["tasks", None], lines["vault", "secret:a"]
    assert tasks["level"] == "work"
    assert tasks["through"] == [{"kind": "role", "id": role.id, "name": "does-the-tasks"}]
    assert vault["level"] is None
    [value] = vault["actions"]
    assert (value["name"], value["level"], value["mode"]) == (
        "security.secret.read",
        "by_name",
        "approve",
    )


def test_a_single_right_that_does_not_count_is_told(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("reads-tasks", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=READ)
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    single = core.permissions.grant(agent, by=admin, pattern=WRITE)
    found = may.overview(core, agent)
    assert found["asleep"] == [single.id]
    # With a key without a role it counts there, and the two ways are told apart.
    core.identities.issue_token(agent.id, "plain")
    found = may.overview(core, agent)
    assert found["asleep"] == []
    assert [[w["way"] for w in one["ways"]] for one in found["may"]] == [["key"], ["key"]]
    throughs = [one["lines"][0]["through"][0]["kind"] for one in found["may"]]
    assert sorted(throughs) == ["role", "single"]


def test_ways_that_do_the_same_are_told_once(core: Core) -> None:
    admin = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern="tasks.*")
    core.identities.issue_token(agent.id, "one")
    core.identities.issue_token(agent.id, "two", via="url")
    core.identities.issue_token(agent.id, "less", restriction=Restriction((READ,), None))
    both, less = may.overview(core, agent)["may"]
    assert {w["way"] for w in both["ways"]} == {"key", "address"}
    assert both["lines"][0]["level"] == "manage"
    assert less["ways"][0]["limited"]
    assert less["lines"][0]["level"] == "look"


def test_a_place_inside_another_only_when_it_differs(core: Core) -> None:
    admin = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern=READ, excluded=("board:closed",))
    core.permissions.grant(agent, by=admin, pattern=READ, scope="board:same")
    core.permissions.grant(agent, by=admin, pattern=WRITE, scope="board:more")
    core.identities.issue_token(agent.id, "one")
    lines = _lines(core, agent)
    assert set(lines) == {("tasks", p) for p in (None, "board:closed", "board:more")}
    assert lines["tasks", "board:closed"]["except"]
    assert lines["tasks", "board:closed"]["actions"] == []
    assert not lines["tasks", "board:more"]["except"]


def test_a_place_of_another_part_has_no_line(core: Core) -> None:
    """A folder of the vault says nothing about tasks, whatever is limited to it."""
    admin = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern="*.read", excluded=("vault:private",))
    core.identities.issue_token(agent.id, "one")
    places = {part for part, place in _lines(core, agent) if place == "vault:private"}
    assert places == {"vault"}
    # A right on one place only shows in the part that knows such places.
    one = core.identities.add("agent-b", Kind.AGENT)
    core.permissions.grant(one, by=admin, pattern="*.read", scope="board:home")
    core.identities.issue_token(one.id, "one")
    assert set(_lines(core, one)) == {("tasks", "board:home")}


def test_a_role_without_a_key_does_nothing(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("reads-tasks", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=READ)
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    core.permissions.grant(agent, by=admin, pattern=WRITE)
    core.identities.revoke_token(str(core.identities.tokens(agent.id)[0]["id"]))
    # Nothing works, so nothing is said to sleep beside something that does.
    assert may.overview(core, agent) == {"may": [], "asleep": [], "roles_asleep": False}
    # A key without the role: the single right counts, and the role is what sleeps.
    core.identities.issue_token(agent.id, "plain")
    found = may.overview(core, agent)
    assert found["roles_asleep"]
    assert found["asleep"] == []
    assert found["may"][0]["lines"][0]["through"][0]["kind"] == "single"


def test_the_agent_of_mvd_itself_needs_no_key(core: Core) -> None:
    own.make_agent(core)
    agent = core.identities.get(own.agent_id(core) or "")
    assert agent is not None
    [one] = may.overview(core, agent)["may"]
    assert [w["way"] for w in one["ways"]] == ["role"]


def test_who_is_paused_may_nothing_now(core: Core) -> None:
    admin = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=admin, pattern=READ)
    core.identities.issue_token(agent.id, "one")
    core.identities.set_active(agent.id, False)
    paused = core.identities.get(agent.id)
    assert paused is not None
    assert may.overview(core, paused)["may"] == []


def test_a_role_of_a_person_does_not_count_in_their_own_session(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("reads-tasks", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=READ)
    person = core.identities.add("person-b", Kind.PERSON)
    assert not may.overview(core, person)["roles_asleep"]
    core.roles.assign(role.id, by=admin, principal=person)
    assert may.overview(core, person)["roles_asleep"]


def test_it_is_only_for_who_may_read_agents_and_roles(core: Core) -> None:
    admin = _admin(core)
    client = TestClient(create_app(core))
    some = core.identities.add("agent-a", Kind.AGENT)
    _, key = core.identities.issue_token(some.id, "one")
    headers = {"Authorization": f"Bearer {key}"}
    path = f"/api/core/principals/{admin.id}/may"
    assert client.get(path).status_code == 401
    assert client.get(path, headers=headers).status_code == 403
    core.permissions.grant(some, by=admin, pattern="core.principal.read")
    assert client.get(path, headers=headers).status_code == 403
    core.permissions.grant(some, by=admin, pattern="core.role.read")
    found = client.get(path, headers=headers)
    assert found.status_code == 200, found.text
    assert found.json()["may"][0]["ways"][0]["way"] == "person"
    assert client.get("/api/core/principals/p_none/may", headers=headers).status_code == 404


def test_a_role_says_what_it_gives(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("reads-tasks", by=admin)
    assert may.of_role(core, role) == {"lines": [], "refused": []}
    core.permissions.grant_holder(role.holder, by=admin, pattern=READ)
    core.permissions.grant_holder(role.holder, by=admin, pattern=WRITE, scope="board:home")
    wide, home = may.of_role(core, role)["lines"]
    assert (wide["part"], wide["place"], wide["level"]) == ("tasks", None, "look")
    assert home["place"] == "board:home"
    assert {a["name"] for a in home["actions"]} == {READ, WRITE}
    # The page of whoever has the role says the same.
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    [one] = may.overview(core, agent)["may"]
    without = [{k: v for k, v in line.items() if k != "through"} for line in one["lines"]]
    assert without == [{k: v for k, v in line.items() if k != "through"} for line in (wide, home)]


def test_who_can_reach_a_place(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("keeps-home", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="tasks.*", scope="board:home")
    core.roles.connect(role.id, "agent-a", by=admin, days=1)
    reads = core.identities.add("agent-b", Kind.AGENT)
    core.permissions.grant(reads, by=admin, pattern=READ, excluded=("board:closed",))
    core.identities.issue_token(reads.id, "one")
    core.identities.issue_token(reads.id, "two")
    no_key = core.identities.add("agent-c", Kind.AGENT)
    core.permissions.grant(no_key, by=admin, pattern=READ)

    def told(place: str) -> dict[str, tuple[str, str]]:
        found = may.reach(core, place) or []
        assert len({one["name"] for one in found}) == len(found)
        return {o["name"]: (o["lines"][0]["level"], o["lines"][0]["part"]) for o in found}

    home = told("board:home")
    assert next(iter(home)) == "person-a"
    assert home["agent-a"] == ("manage", "tasks")
    assert home["agent-b"] == ("look", "tasks")
    assert "agent-c" not in home
    assert set(told("board:closed")) == {"person-a"}
    assert may.reach(core, "odd:x") is None


def test_the_new_answers_ask_for_the_right_to_see_them(core: Core) -> None:
    admin = _admin(core)
    client = TestClient(create_app(core))
    role = core.roles.create_role("empty", by=admin)
    some = core.identities.add("agent-a", Kind.AGENT)
    _, key = core.identities.issue_token(some.id, "one")
    headers = {"Authorization": f"Bearer {key}"}
    reach, of_role = "/api/core/reach?place=", f"/api/core/estate/roles/{role.id}/may"
    core.permissions.grant(
        some, by=admin, pattern="core.principal.read", scope=f"principal:{some.id}"
    )
    core.permissions.grant(some, by=admin, pattern="core.role.read", scope="role:x")
    assert client.get(reach + "board:home", headers=headers).status_code == 403
    assert client.get(of_role, headers=headers).status_code == 403
    core.permissions.grant(some, by=admin, pattern="core.principal.read")
    assert client.get(reach + "board:home", headers=headers).status_code == 403
    core.permissions.grant(some, by=admin, pattern="core.role.read")
    assert client.get(reach + "board:home", headers=headers).status_code == 200
    assert client.get(of_role, headers=headers).json() == {"lines": [], "refused": []}
    assert client.get(reach + "odd:x", headers=headers).status_code == 400
    assert client.get(reach + "no place", headers=headers).status_code == 400
    missing = "/api/core/estate/roles/r_0000000000000000/may"
    assert client.get(missing, headers=headers).status_code == 404
