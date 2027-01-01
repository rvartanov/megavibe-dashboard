"""``mvd rights plan``: what the next steps of ADR 0028 would change, only read."""

from __future__ import annotations

import stat
from collections.abc import Iterator
from pathlib import Path

import pytest
from older import as_before
from test_rights_list import EN, READ, WRITE, _admin, _files

from mvd import cli
from mvd.app import build_core, rights_plan
from mvd.core.context import Core
from mvd.core.identity import Kind, Restriction, Sort
from mvd.core.permissions import Mode
from mvd.core.rights_plan import Item
from mvd.tasks.port import new_fields
from mvd.tasks.store import Tasks


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    yield built
    built.store.close()


def _plan(core: Core) -> dict[tuple[str, str], Item]:
    found, migrated = rights_plan(core.store.path.parent)
    assert not migrated
    known = {(i.kind, i.name, i.values.get("source")): i for i in found}
    assert len(known) == len(found)
    return {(kind, name): i for (kind, name, _), i in known.items()}


def test_the_sort_is_asked_when_mvd_cannot_see_it(core: Core) -> None:
    _admin(core)
    keyed = core.identities.add("agent-a", Kind.AGENT)
    core.identities.issue_token(keyed.id, "key")
    core.identities.add("agent-b", Kind.AGENT)
    machine = core.identities.add("machine.server-a", Kind.AGENT)
    core.identities.issue_token(machine.id, "key")
    paused = core.identities.add("agent-c", Kind.AGENT)
    core.identities.set_active(paused.id, False)
    plan = _plan(core)
    assert plan["sort_ask", "agent-a"].asks
    assert ("folded", "agent-b") in plan
    assert ("sort_machine", "machine.server-a") in plan
    assert ("paused", "agent-c") in plan
    assert not any(name == "person-a" and kind.startswith("sort") for kind, name in plan)
    # A machine does not talk, and neither does who cannot get in.
    assert {name for kind, name in plan if kind == "talks"} == {"agent-a"}


def test_several_keys_are_the_same_or_differ(core: Core) -> None:
    admin = _admin(core)
    for name, limits in (
        ("agent-a", (None, None)),
        ("agent-b", (None, Restriction((READ,)))),
    ):
        who = core.identities.add(name, Kind.AGENT)
        core.permissions.grant(who, by=admin, pattern=WRITE)
        for n, limit in enumerate(limits):
            core.identities.issue_token(who.id, f"key-{n}", restriction=limit)
    core.identities.issue_token(admin.id, "script", restriction=Restriction((READ,)))
    # Also one that is this person as themselves, as `mvd init` makes it.
    core.identities.issue_token(admin.id, "init")
    # The same rights, but one of them comes through a role.
    role = core.roles.create_role("makes-tasks", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern=WRITE)
    third, _, _ = core.roles.connect(role.id, "agent-c", by=admin, days=1)
    core.permissions.grant(third, by=admin, pattern=WRITE)
    core.identities.issue_token(third.id, "second")
    plan = _plan(core)
    assert ("keys_same", "agent-a") in plan
    assert [line["label"] for line in plan["keys_differ", "agent-b"].lines] == ["key-0", "key-1"]
    # Only the key of a role makes itself last longer today.
    [renews] = plan["ends", "agent-c"].lines
    assert renews["ends"]
    assert ("ends", "agent-b") not in plan
    assert ("keys_differ", "agent-c") in plan
    assert {x["label"] for x in plan["keys_of_person", "person-a"].lines} == {"script", "init"}


def test_what_sleeps_through_a_group_or_without_a_key(core: Core) -> None:
    admin = _admin(core)
    group = core.roles.create_group("group-a", by=admin)
    core.permissions.grant_holder(group.holder, by=admin, pattern=WRITE)
    through = core.roles.create_role("reads-pages", by=admin)
    core.permissions.grant_holder(through.holder, by=admin, pattern=READ)
    core.roles.assign(through.id, by=admin, group_id=group.id)
    role = core.roles.create_role("keeps-the-wiki", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="docs.page.write")
    agent = core.identities.add("agent-a", Kind.AGENT)
    given = core.roles.assign(role.id, by=admin, principal=agent)
    core.identities.issue_token(agent.id, "key", assignment=given.id)
    core.roles.add_member(group.id, agent, by=admin)
    # One without a key, as MVD's own Concierge is.
    inside = core.identities.add("agent-b", Kind.AGENT)
    core.roles.assign(role.id, by=admin, principal=inside)
    core.permissions.grant(inside, by=admin, pattern=WRITE)
    as_before(core.store)
    plan = _plan(core)
    assert [x["action"] for x in plan["asleep_groups", "agent-a"].lines] == [WRITE]
    assert [x["action"] for x in plan["asleep_roles", "agent-a"].lines] == [READ]
    assert [x["action"] for x in plan["asleep_rights", "agent-b"].lines] == [WRITE]
    assert plan["group", "group-a"].lines == (
        {"member": "agent-a"},
        {"role": "reads-pages"},
        {"gives": WRITE, "place": ""},
    )


def test_what_a_person_decides_asks_first_through_a_role(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("manages-roles", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.role.manage")
    who = core.identities.add("person-b", Kind.PERSON)
    core.roles.assign(role.id, by=admin, principal=who)
    as_before(core.store)
    [line] = _plan(core)["asleep_roles", "person-b"].lines
    assert (line["before"], line["after"]) == ("no", "approve")


def test_a_sort_that_was_said_is_not_asked_again(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("keeps-the-wiki", by=admin)
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    assert ("sort_ask", "agent-a") in _plan(core)
    core.identities.set_sort(agent.id, Sort.AI)
    assert not any(kind.startswith("sort") for kind, _ in _plan(core))


def test_a_role_that_is_off_is_said(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("keeps-the-wiki", by=admin)
    core.roles.connect(role.id, "agent-a", by=admin, days=1)
    core.roles.set_role_active(role.id, False, by=admin)
    plan = _plan(core)
    assert plan["role_off", "agent-a"].lines == ({"name": "keeps-the-wiki"},)
    assert ("folded", "agent-a") not in plan


def test_a_role_that_is_off_or_past_through_a_group(core: Core) -> None:
    admin = _admin(core)
    group = core.roles.create_group("group-a", by=admin)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.roles.add_member(group.id, agent, by=admin)
    off = core.roles.create_role("is-off", by=admin)
    past = core.roles.create_role("is-past", by=admin)
    core.roles.assign(off.id, by=admin, group_id=group.id)
    given = core.roles.assign(past.id, by=admin, group_id=group.id)
    core.roles.set_role_active(off.id, False, by=admin)
    core.roles.set_role_active(past.id, False, by=admin)
    with core.store.transaction() as conn:
        past_end = ("2026-01-01T00:00:00+00:00", given.id)
        conn.execute("UPDATE assignment SET ends_at = ? WHERE id = ?", past_end)
    plan = _plan(core)
    assert plan["role_off", "agent-a"].lines == ({"name": "is-off"},)
    assert plan["group", "group-a"].lines == ({"member": "agent-a"}, {"role": "is-off"})


def test_who_talks_in_one_place_gains_too_and_who_asks_first_does_not(core: Core) -> None:
    admin = _admin(core)
    for name, rest in (
        ("agent-a", {}),
        ("agent-b", {"scope": "conversation:x"}),
        ("agent-c", {"mode": Mode.APPROVE}),
    ):
        who = core.identities.add(name, Kind.AGENT)
        core.permissions.grant(who, by=admin, pattern="communication.*", **rest)
        core.identities.issue_token(who.id, "key")
    assert {n for k, n in _plan(core) if k == "talks" and n != "person-a"} == {"agent-b"}


def test_what_sleeps_and_what_a_yes_would_open(core: Core) -> None:
    admin = _admin(core)
    role = core.roles.create_role("keeps-the-wiki", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="docs.page.write")
    agent, _, _ = core.roles.connect(role.id, "agent-a", by=admin, days=1)
    core.permissions.grant(agent, by=admin, pattern=WRITE, scope="board:a")
    # Adding up also makes something stricter.
    core.permissions.grant(agent, by=admin, pattern="docs.page.write", mode=Mode.APPROVE)
    as_before(core.store)
    item = _plan(core)["asleep_rights", "agent-a"]
    assert item.asks
    assert sorted((x["action"], x["place"], x["before"], x["after"]) for x in item.lines) == [
        ("docs.page.write", "", "free", "approve"),
        (WRITE, "board:a", "no", "free"),
    ]
    # And the other way round: a key without a role, of who has one too.
    other = core.identities.add("agent-b", Kind.AGENT, created_by="system:mvd")
    core.permissions.grant(other, by=admin, pattern="docs.page.write")
    core.identities.issue_token(other.id, "key")
    core.roles.assign(role.id, by=admin, principal=other)
    as_before(core.store)
    assert _plan(core)["asleep_same", "agent-b"].values == {"source": "roles"}
    # The limit of a key holds then too.
    third, _, _ = core.roles.connect(role.id, "agent-c", by=admin, days=1)
    core.permissions.grant(third, by=admin, pattern=WRITE)
    as_before(core.store)
    with core.store.transaction() as conn:
        conn.execute("UPDATE token SET patterns = '[\"docs.*\"]' WHERE principal = ?", (third.id,))
    assert _plan(core)["asleep_same", "agent-c"].values == {"source": "rights"}


def test_names_groups_and_addresses(core: Core) -> None:
    admin = _admin(core)
    core.roles.create_role("agent-a", by=admin)
    head = core.identities.add("agent-a", Kind.AGENT, beside_role=True)
    core.roles.create_group("group-a", by=admin)
    core.permissions.grant(head, by=admin, pattern="core.proposal.decide", bootstrap=True)
    for who in (admin, head):
        core.permissions.grant(
            who, by=admin, bootstrap=True, pattern="security.secret.read", scope="folder:a"
        )
    core.identities.issue_token(head.id, "address", via="url")
    plan = _plan(core)
    assert plan["double", "agent-a"].asks
    # Nobody ever stood for others here.
    assert not any(kind == "connections" for kind, _ in plan)
    assert ("decides_nothing", "agent-a") in plan
    assert plan["address_risky", "agent-a"].lines == ({"action": "security.secret.read"},)
    assert plan["group", "group-a"].step == 5


def test_the_tasks_of_who_once_stood_for_others_are_said(core: Core) -> None:
    admin = _admin(core)
    head = core.identities.add("agent-a", Kind.AGENT)
    under = core.identities.add("agent-b", Kind.AGENT)
    # As a database from before that ended has it.
    with core.store.transaction() as conn:
        conn.execute("UPDATE principal SET connection_of = ? WHERE id = ?", (head.id, under.id))
    assert ("connections", "agent-a") not in _plan(core)
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="tasks.*", scope="board:estate")
    Tasks(core.store).add(admin, "estate", new_fields(head.id, None, "A"))
    found = _plan(core)["connections", "agent-a"]
    assert (found.values, found.asks) == ({"count": 1, "tasks": 1}, True)
    assert found.lines == ({"name": "agent-b"},)


def test_the_command_only_reads_and_writes_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    assert cli.main(["init", "--data", str(data), "--admin", "admin-a"], EN) == 0
    core = build_core(data)
    admin = core.identities.by_name("admin-a")
    assert admin is not None
    role = core.roles.create_role("agent-a", by=admin)
    agent, _, token = core.roles.connect(role.id, "agent-b", by=admin, days=1)
    core.permissions.grant(agent, by=admin, pattern=WRITE)
    as_before(core.store)
    core.roles.create_group("group-a", by=admin)
    core.identities.issue_token(agent.id, "made\n## up")
    core.store.close()
    held = _files(data)
    capsys.readouterr()
    for lang in ("en", "nl"):
        out, env = tmp_path / f"plan-{lang}.md", {"MVD_LANG": lang}
        said = cli.main(["rights", "plan", "--data", str(data), "--out", str(out)], env)
        assert said == 0
        assert _files(data) == held
        assert stat.S_IMODE(out.stat().st_mode) == 0o600
        text = out.read_text()
        assert "agent-b" in text
        assert f"({WRITE}), " in text
        assert "made ## up" in text
        assert "cli." not in text
        assert "{" not in text
        assert token is not None
        assert token not in text
    assert cli.main(["rights", "plan", "--data", str(data), "--out", str(out)], EN) == 1
    gone = tmp_path / "new.md"
    assert cli.main(["rights", "plan", "--data", str(tmp_path), "--out", str(gone)], EN) == 2
    assert not gone.exists()
