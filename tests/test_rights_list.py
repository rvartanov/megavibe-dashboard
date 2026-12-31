"""``mvd rights``: what everybody may do, written down and compared (ADR 0028 decision 21)."""

from __future__ import annotations

import hashlib
import json
import random
import stat
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from older import as_before

from mvd import cli
from mvd.app import DOMAINS, build_core, rights_list
from mvd.core import permissions as counting
from mvd.core import rights_list as listing
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.permissions import Mode, RoleTemplate
from mvd.core.rights_list import Difference, Migrated, NotAList, at, differences

EN = {"MVD_LANG": "en"}
READ, WRITE, SEEN = "docs.page.read", "tasks.task.create", "monitoring.status.read"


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
    return who


def _everybody(core: Core) -> dict[str, Any]:
    return dict(json.loads(json.dumps(rights_list(core.store.path.parent))))


def _ways(core: Core, name: str) -> dict[str, dict[str, Any]]:
    """Each way in with its rights, without what everybody may do."""
    found = {w["way"]: w for w in _everybody(core)["ways"].values() if w["name"] == name}
    for way in found.values():
        way["rights"] = {
            action: places
            for action, places in way["rights"].items()
            if not core.actions.get(action).everyone or places != {"": "free"}
        }
    return found


def test_the_answer_names_the_grants_it_comes_from(core: Core) -> None:
    admin = _admin(core)
    who = core.identities.add("agent-a", Kind.AGENT)
    wide = core.permissions.grant(who, by=admin, pattern="docs.*")
    core.permissions.grant(who, by=admin, pattern=WRITE)
    strict = core.permissions.grant(
        who, by=admin, pattern="docs.page.write", scope="space:a", mode=Mode.APPROVE
    )
    both = core.permissions.answer(who, "docs.page.write", "space:a/page")
    assert both.mode is Mode.APPROVE
    assert set(both.because) == {wide, strict}
    assert core.permissions.answer(who, "docs.page.write").because == (wide,)
    nothing = core.permissions.answer(who, "core.role.manage")
    assert nothing.mode is None
    assert nothing.because == ()


def test_the_list_says_what_the_check_says_at_every_place(core: Core) -> None:
    """Random grants, exceptions and limits: at every place, named or not, the same answer."""
    admin = _admin(core)
    dice = random.Random(28)  # noqa: S311 (made-up data)
    places = [f"space:{a}{b}{c}" for a in "ab" for b in ("", "/x", "/y") for c in ("", "/deep")]
    patterns = ["docs.*", "docs.page.write", READ, "*.read", "tasks.*", WRITE, "core.role.manage"]
    asked = [READ, "docs.page.write", WRITE, SEEN, "core.role.manage"]
    seen = set()
    for n in range(40):
        who = core.identities.add(f"agent-{n}", Kind.AGENT)
        for _ in range(dice.randint(1, 4)):
            scope = dice.choice([None, *places])
            inside = [p for p in places if scope is None or p.startswith(f"{scope}/")]
            cut = dice.sample(inside, min(len(inside), dice.randint(0, 2)))
            core.permissions.grant(
                who,
                by=admin,
                pattern=dice.choice(patterns),
                scope=scope,
                mode=dice.choice(list(Mode)),
                excluded=tuple(p for p in cut if not any(p.startswith(f"{o}/") for o in cut)),
            )
        if n % 3 == 0:
            limit = Restriction(("docs.*", "tasks.*"), dice.choice(places), (dice.choice(places),))
            who = replace(who, restriction=limit)
        found = listing.of(core.permissions, core.actions, who)
        for action in asked:
            for place in [None, "elsewhere:z", *places, *(f"{p}/new/one" for p in places)]:
                mode = core.permissions.mode(who, action, place)
                said = at(found.get(action, {}), place or "")
                assert said == (mode.value if mode else "no"), (n, action, place)
                seen.add(said)
    assert seen == {"free", "report", "approve", "no"}


def test_every_way_in_is_there_with_its_own_rights(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("keeps-the-wiki", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="docs.page.write")
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    # From before rights added up: a single right counts for a key without a role, not for the
    # one of the role.
    core.permissions.grant(agent, by=admin, pattern=WRITE)
    as_before(core.store)
    core.identities.issue_token(agent.id, "plain", via="url")
    ended = core.identities.add("agent-b", Kind.AGENT)
    token, _ = core.identities.issue_token(ended.id, "old")
    core.identities.revoke_token(token)
    ways = _ways(core, "agent-a")
    assert ways["key"]["rights"] == {"docs.page.write": {"": "free"}}
    assert ways["key"]["roles"] == ["keeps-the-wiki"]
    assert ways["address"]["rights"] == {WRITE: {"": "free"}}
    assert set(_ways(core, "person-a")) == {"person"}
    assert _ways(core, "agent-b") == {}


def test_a_person_is_one_line_however_often_signed_in(core: Core) -> None:
    admin = _admin(core)
    core.identities.issue_token(admin.id, "one")
    core.identities.issue_token(admin.id, "two")
    assert len(_everybody(core)["ways"]) == 1


def test_who_is_paused_or_has_a_role_that_is_off_is_compared_too(core: Core) -> None:
    """Wider rights for somebody who sleeps show at once, not only after switching on again."""
    admin = _admin(core)
    role = core.roles.create_role("keeps-the-wiki", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=READ)
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    awake = _everybody(core)
    assert awake["asleep"] == {"people": {}}

    def pause(active: bool) -> None:
        core.identities.set_active(agent.id, active)

    def switch(active: bool) -> None:
        core.roles.set_role_active(role.id, active, by=admin)

    for change in (pause, switch):
        change(False)
        paused = _everybody(core)
        assert _ways(core, "agent-a") == {}
        assert not [d for d in differences(awake, paused) if d.wider]
        grant = core.permissions.grant_holder(role.holder, by=admin, pattern=WRITE)
        more = [d for d in differences(paused, _everybody(core)) if d.wider]
        assert {(d.name, d.kind, d.action, d.asleep) for d in more} == {
            ("agent-a", "key", WRITE, True),
            ("agent-a", "role", WRITE, True),
        }
        core.permissions.revoke_holder(grant.id)
        change(True)
        again = [d for d in differences(paused, _everybody(core)) if d.wider]
        assert again
        assert not any(d.asleep for d in again)


def test_a_role_that_is_off_does_not_hide_that_another_became_freer(core: Core) -> None:
    admin = _admin(core)
    roles = [core.roles.create_role(name, by=admin) for name in ("one", "two", "three")]
    for role in roles[1:]:
        core.permissions.grant_holder(role.holder, by=admin, pattern=WRITE, mode=Mode.APPROVE)
    agent = core.identities.add("agent-a", Kind.AGENT)
    first, *_ = [core.roles.assign(role.id, by=admin, principal=agent) for role in roles]
    core.identities.issue_token(agent.id, "key", assignment=first.id)
    core.identities.set_active(agent.id, False)
    for role in roles[1:]:
        core.roles.set_role_active(role.id, False, by=admin)
    before = _everybody(core)
    core.permissions.grant_holder(roles[0].holder, by=admin, pattern=WRITE)
    more = [d for d in differences(before, _everybody(core)) if d.wider and d.kind == "key"]
    assert [(d.action, d.before, d.after) for d in more] == [(WRITE, "no", "free")]


def test_an_agent_acts_in_its_role_with_and_without_a_key(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("answers", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=READ)
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1, via=None)
    as_before(core.store)
    bare = _everybody(core)
    [way] = _ways(core, "agent-a").values()
    assert (way["way"], way["rights"]) == ("role", {READ: {"": "free"}})
    # A key that does not carry the role leaves the role in the list, and so does its end.
    token, _ = core.identities.issue_token(agent.id, "plain")
    keyed = _everybody(core)
    assert set(_ways(core, "agent-a")) == {"role", "key"}
    core.permissions.grant_holder(role.holder, by=admin, pattern=WRITE)
    [more] = differences(keyed, _everybody(core))
    assert (more.kind, more.action, more.wider) == ("role", WRITE, True)
    core.identities.revoke_token(token)
    # Only talking with the key that is gone.
    gone = differences(keyed, bare)
    assert {d.kind for d in gone} == {"key"}
    assert all(core.actions.get(d.action).everyone and not d.wider for d in gone)


def test_a_person_with_two_roles_that_are_off(core: Core) -> None:
    admin = _admin(core)
    roles = [core.roles.create_role(name, by=admin) for name in ("one", "two")]
    person = core.identities.add("person-b", Kind.PERSON)
    first, _ = [core.roles.assign(role.id, by=admin, principal=person) for role in roles]
    core.identities.issue_token(person.id, "key", assignment=first.id)
    for role in roles:
        core.roles.set_role_active(role.id, False, by=admin)
    before = _everybody(core)
    core.permissions.grant_holder(roles[1].holder, by=admin, pattern=WRITE)
    assert any(d.wider for d in differences(before, _everybody(core)))


def test_the_rules_have_a_mark(core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two lists that a new version made cannot show what that version changes."""
    was = listing.rules(core.permissions, core.actions)
    assert _everybody(core)["rules"] == was
    monkeypatch.setattr(counting, "COUNTING", counting.COUNTING + 1)
    assert listing.rules(core.permissions, core.actions) != was
    monkeypatch.undo()
    core.permissions.add_roles([RoleTemplate("more", "role.admin", ("docs.*",))])
    assert listing.rules(core.permissions, core.actions) != was


def test_a_list_of_what_an_update_will_make_is_no_earlier_list(core: Core) -> None:
    _admin(core)
    now = _everybody(core)
    assert not now["migrated"]
    later = {**now, "migrated": True}
    assert differences(now, later) == []
    with pytest.raises(Migrated):
        differences(later, now)


def _principals(core: Core) -> Iterator[Principal]:
    """One of every kind that can ask something."""
    admin = _admin(core)
    role = core.roles.create_role("keeps-the-wiki", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="docs.*", mode=Mode.REPORT)
    agent, assignment, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    acting = replace(agent, assignment=assignment.id, role=role.name, roles=(role.name,))
    readers = core.roles.create_role("readers", by=admin)
    core.permissions.grant_holder(readers.holder, by=admin, pattern=READ, scope="space:a")
    member = core.identities.add("agent-b", Kind.AGENT)
    core.roles.assign(readers.id, by=admin, principal=member)
    yield from (admin, member, acting)
    yield replace(admin, active=False)
    yield replace(admin, via="agent:agent-a")
    yield replace(admin, asks=frozenset({WRITE}))
    yield replace(admin, restriction=Restriction(("docs.*",), "space:a", ("space:b",)))
    yield replace(admin, within=acting)
    yield replace(acting, within=replace(admin, asks=frozenset({"docs.page.write"})))


def test_an_answer_has_a_reason_exactly_when_it_is_yes(core: Core) -> None:
    said = set()
    for who in _principals(core):
        for action in (READ, "docs.page.write", WRITE, "core.role.manage", "no.such.action"):
            for place in (None, "space:a", "space:b/page"):
                answer = core.permissions.answer(who, action, place)
                assert answer.mode is core.permissions.mode(who, action, place)
                assert core.permissions.allowed(who, action, place) is (answer.mode is not None)
                assert bool(answer.because) is (answer.mode is not None)
                said.add(answer.mode)
    assert said == {None, *Mode}


def _list(rights: dict[str, dict[str, str]], actions: list[str] | None = None) -> dict[str, Any]:
    way = {"name": "agent-a", "kind": "agent", "way": "key", "label": "", "roles": []}
    return {
        "format": 1,
        "made_at": "",
        "version": "0",
        "migrated": False,
        "actions": actions or [READ, WRITE],
        "rules": "",
        "asleep": {"people": {}},
        "ways": {"token:1": {**way, "rights": rights}},
    }


def _short(found: list[Difference]) -> list[tuple[str, str, str, str, bool]]:
    return [(d.action, d.place, d.before, d.after, d.wider) for d in found]


def test_what_is_wider_and_what_is_narrower() -> None:
    before = _list({WRITE: {"board:a": "approve"}, READ: {"": "free", "space:x": "no"}})
    after = _list({WRITE: {"board:a": "free"}, READ: {"space:y": "free"}})
    assert _short(differences(before, after)) == [
        # Not told for "space:x" and "space:y": nothing changes there.
        (READ, "", "free", "no", False),
        (WRITE, "board:a", "approve", "free", True),
    ]
    assert differences(before, before) == []


def test_a_right_that_moves_inside_a_place_is_seen() -> None:
    before = _list({READ: {"space:a": "free", "space:a/secret": "no"}})
    after = _list({READ: {"space:a": "free"}})
    assert _short(differences(before, after)) == [(READ, "space:a/secret", "no", "free", True)]
    assert _short(differences(after, before)) == [(READ, "space:a/secret", "free", "no", False)]


def test_a_new_way_in_and_a_new_action_count_as_wider() -> None:
    none = {**_list({}), "ways": {}}
    [way] = differences(none, _list({READ: {"": "free"}}))
    assert (way.wider, way.new_way, way.new_action) == (True, True, False)
    [action] = differences(_list({}, [READ]), _list({WRITE: {"": "free"}}))
    assert (action.wider, action.new_way, action.new_action) == (True, False, True)
    [gone] = differences(_list({READ: {"": "free"}}), none)
    assert not gone.wider


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        {**_list({}), "format": 2},
        _list({READ: {"": "maybe"}}),
        _list({READ: {}}),
        {**_list({}), "ways": {"token:1": None}},
        {**_list({}), "ways": []},
        {**_list({}), "actions": None},
        {**_list({}), "actions": [[]]},
        {**_list({}), "migrated": None},
        {**_list({}), "rules": None},
        {**_list({}), "asleep": {}},
        {**_list({}), "ways": {"token:1": {"name": "a", "way": "zz", "rights": {}}}},
    ],
)
def test_something_else_is_no_list(bad: Any) -> None:
    with pytest.raises(NotAList):
        differences(_list({}), bad)
    with pytest.raises(NotAList):
        differences(bad, _list({}))


def _files(path: Path) -> dict[str, str]:
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in path.glob("mvd.db")}


def test_the_command_reads_only_and_keeps_its_file_private(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    assert cli.main(["init", "--data", str(data), "--admin", "admin-a"], EN) == 0
    token = capsys.readouterr().out
    first, second = tmp_path / "before.json", tmp_path / "after.json"
    held = _files(data)
    assert held
    assert cli.main(["rights", "list", "--data", str(data), "--out", str(first)], EN) == 0
    assert _files(data) == held
    assert stat.S_IMODE(first.stat().st_mode) == 0o600
    assert all(word not in first.read_text() for word in token.split() if len(word) > 30)
    # Never over a file that is there.
    assert cli.main(["rights", "list", "--data", str(data), "--out", str(first)], EN) == 1

    core = build_core(data)
    try:
        admin = core.identities.by_name("admin-a")
        assert admin is not None
        agent = core.identities.add("agent-a", Kind.AGENT)
        core.permissions.grant(agent, by=admin, pattern=WRITE, scope="board:a")
        core.identities.issue_token(agent.id, "key")
        # Also while MVD has the database open.
        assert cli.main(["rights", "list", "--data", str(data), "--out", str(second)], EN) == 0
    finally:
        core.store.close()
    capsys.readouterr()
    assert cli.main(["rights", "compare", str(first), str(first)], EN) == 0
    assert cli.main(["rights", "compare", str(second), str(first)], EN) == 0
    said = capsys.readouterr().out
    assert "Less, or stricter: 7" in said  # with the six that everybody may do
    assert "by the same rules" in said
    assert cli.main(["rights", "compare", str(first), str(second)], EN) == 1
    out = capsys.readouterr().out
    assert f"agent-a (key): {WRITE}, board:a: no -> free (new way in)" in out


def test_what_cannot_be_read_is_said(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "list.json"
    assert cli.main(["rights", "list", "--data", str(tmp_path), "--out", str(out)], EN) == 2
    assert not out.exists()
    (tmp_path / "broken").write_text("no json")
    broken = str(tmp_path / "broken")
    assert cli.main(["rights", "compare", broken, broken], EN) == 2
    assert "not a list" in capsys.readouterr().err


def test_an_older_database_is_not_migrated(tmp_path: Path) -> None:
    built = build_core(tmp_path, [d for d in DOMAINS if d.name in ("core", "docs")])
    _admin(built)
    built.store.close()
    held = _files(tmp_path)
    found = rights_list(tmp_path)
    assert len(found["ways"]) == 1
    assert found["migrated"]
    assert _files(tmp_path) == held
