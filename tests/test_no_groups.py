"""Groups that hold rights are gone (ADR 0028 decisions 6 and 20): a database without one is
migrated with every right as it was, one with a group is refused and stays as it was."""

from __future__ import annotations

import itertools
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_rights_list import EN, READ, WRITE, _admin

from mvd import cli
from mvd.app import build_core, rights_list
from mvd.core.context import Core
from mvd.core.identity import Identities, Kind
from mvd.core.oauth import digest
from mvd.core.permissions import Mode, Permissions
from mvd.core.rights_list import differences
from mvd.core.roles import Roles
from mvd.core.storage import InTheWayError, Schema, Store
from mvd.files.store import Boxes
from mvd.tasks.port import new_fields
from mvd.tasks.store import Tasks

DOCS = Path(__file__).parents[1] / "docs" / "migration"
GONE = ("principal_group", "group_member", "umbrella_member")
AT = "2026-01-01T00:00:00+00:00"
GROUP = f"INSERT INTO principal_group VALUES ('grp_a', 'group-a', 'group', 'person-a', '{AT}')"


def _before(schema: Schema) -> Schema:
    """The schema as the version with groups had it."""
    kept = itertools.takewhile(lambda m: not m.without, schema.migrations)
    return replace(schema, migrations=tuple(kept))


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """The data directory of a version with groups: a role, a right and a key that uses it."""
    with closing_core(tmp_path / "new") as new:
        schemas, actions = [_before(s) for s in new.store.schemas], new.actions
        templates = new.permissions.roles()
    path = tmp_path / "data" / "mvd.db"
    with Store(path, schemas) as store:
        permissions = Permissions(store, actions)
        there = {t.name for t in permissions.roles()}
        permissions.add_roles(t for t in templates if t.name not in there)
        identities = Identities(store)
        roles = Roles(store, identities, permissions)
        admin = identities.add("person-a", Kind.PERSON)
        for pattern in ("*", "core.token.issue", "core.grant.manage", "core.role.manage"):
            permissions.grant(admin, by=admin, bootstrap=True, pattern=pattern)
        role = roles.create_role("role-a", by=admin)
        permissions.grant_holder(role.holder, by=admin, pattern=READ, scope="space:a")
        permissions.grant_holder(role.holder, by=admin, pattern=WRITE, mode=Mode.APPROVE)
        for name in ("agent-a", "agent-b"):
            agent, given, _ = roles.connect(role.id, name, by=admin, days=5)
            permissions.grant(agent, by=admin, pattern="docs.page.write", scope="space:b")
        roles.end_assignment(given.id, by=admin)
        Tasks(store).add(admin, "estate", new_fields(admin.id, None, "A"))
        Boxes(store).add(admin, "scans", "Scans", "", [("principal", admin.id)])
    return path.parent


class closing_core:
    def __init__(self, path: Path) -> None:
        self.core = build_core(path, environ={})

    def __enter__(self) -> Core:
        return self.core

    def __exit__(self, *_: object) -> None:
        self.core.store.close()


def _run(data: Path, *statements: str) -> None:
    with closing(sqlite3.connect(data / "mvd.db")) as conn:
        for statement in statements:
            conn.execute(statement)
        conn.commit()


def _all(data: Path) -> list[str]:
    with closing(sqlite3.connect(data / "mvd.db")) as conn:
        return list(conn.iterdump())


def _rows(data: Path, sql: str) -> list[Any]:
    with closing(sqlite3.connect(data / "mvd.db")) as conn:
        return conn.execute(sql).fetchall()


def test_without_groups_the_tables_go_and_every_right_stays(data: Path) -> None:
    shown = (
        "SELECT id, role, principal, created_by, created_at, ends_at, ended_at, adds_up"
        " FROM assignment ORDER BY rowid",
        "SELECT id, role, template, pattern, scope, granted_by, granted_at, mode, excluded, actions"
        " FROM holder_grant ORDER BY rowid",
        "SELECT id, principal, assignment, expires_at FROM token ORDER BY rowid",
        "SELECT * FROM given ORDER BY rowid",
        "SELECT * FROM grant_entry ORDER BY rowid",
        "SELECT * FROM dropbox_receiver",
    )
    listed = "SELECT type, name, tbl_name FROM sqlite_master WHERE name NOT LIKE '%group%'"
    before = [_rows(data, sql) for sql in shown]
    objects = {r for r in _rows(data, listed) if r[2] not in GONE}
    assert len(before[0]) == 2
    assert len(before[2]) == 2
    with closing_core(data):
        pass
    assert [_rows(data, sql) for sql in shown] == before
    assert _rows(data, "PRAGMA foreign_key_check") == []
    after = {r for r in _rows(data, listed) if "autoindex" not in r[1]}
    assert after >= {r for r in objects if "autoindex" not in r[1]}
    # Only what a version after that one adds, as a new database has it.
    assert after - objects <= set(_rows(data.parent / "new", listed))
    assert not _rows(data, f"SELECT 1 FROM sqlite_master WHERE name IN {GONE}")
    for table in ("assignment", "holder_grant"):
        assert "grp" not in [r[1] for r in _rows(data, f"PRAGMA table_info({table})")]
    # What refers to an assignment still holds it.
    with (
        closing_core(data) as core,
        pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"),
        core.store.transaction() as conn,
    ):
        conn.execute("DELETE FROM assignment")


def test_a_list_from_the_version_before_compares(data: Path) -> None:
    now = json.loads(json.dumps(rights_list(data)))
    assert now["migrated"]  # this one was made of what the update makes
    with closing_core(data):
        pass
    later = json.loads(json.dumps(rights_list(data)))
    # As the version before wrote it: the same form, by other rules.
    old = {**now, "migrated": False, "rules": "0" * 64}
    assert any(way["rights"] for way in old["ways"].values())
    assert differences(old, later) == []


@pytest.mark.parametrize(
    "rows",
    [
        [GROUP],
        ["INSERT INTO group_member SELECT 'grp_gone', id, 'person-a', '' FROM principal LIMIT 1"],
        [f"INSERT INTO umbrella_member VALUES ('grp_a', 'grp_b', 'person-a', '{AT}')"],
        [
            "INSERT INTO assignment (id, role, grp, created_by, created_at, ended_at)"
            f" SELECT 'as_a', id, 'grp_a', 'person-a', '{AT}', '{AT}' FROM role LIMIT 1"
        ],
        [
            "INSERT INTO holder_grant (id, grp, pattern, granted_by, granted_at)"
            f" VALUES ('hg_a', 'grp_a', '{READ}', 'person-a', '{AT}')"
        ],
        ["UPDATE task SET owner_kind = 'group', owner = 'grp_a'"],
        ["UPDATE dropbox_receiver SET kind = 'group', ref = 'grp_a'"],
    ],
    ids=["group", "member", "umbrella", "ended role", "right", "task", "drop box"],
)
def test_with_anything_of_a_group_it_is_refused_and_untouched(
    data: Path, rows: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    _run(data, *rows)
    before = _all(data)
    with pytest.raises(InTheWayError) as refused:
        build_core(data, environ={})
    assert "docs/migration/groups.md" in str(refused.value)
    assert "mvd rights plan" in str(refused.value)
    assert _all(data) == before
    assert cli.main(["rights", "plan", "--data", str(data), "--out", str(data / "p")], EN) != 0
    assert "groups.md" in capsys.readouterr().err
    assert _all(data) == before


def test_an_older_database_is_refused_before_its_first_step(tmp_path: Path) -> None:
    with closing_core(tmp_path / "new") as new:
        schemas = [
            replace(s, migrations=_before(s).migrations[: 10 if s.name == "identity" else 1])
            for s in new.store.schemas
        ]
    path = tmp_path / "data" / "mvd.db"
    Store(path, schemas).close()
    _run(path.parent, GROUP)
    before = _all(path.parent)
    with pytest.raises(InTheWayError, match="principal_group: 1"):
        build_core(path.parent, environ={})
    assert _all(path.parent) == before
    # The version that wrote it still opens it.
    Store(path, schemas).close()


def _the_way_out(name: str = "groups.md") -> list[str]:
    """The SQL of the guide itself: what every database needs, and what one with ``idle`` does."""
    everybody, with_idle = re.findall(r"```sql\n(.*?)```", (DOCS / name).read_text(), re.S)
    return [everybody, with_idle]


LATER, SOONER = "2999-01-01T00:00:00+00:00", "2998-01-01T00:00:00+00:00"
# How many steps of the permissions schema came with that many of the identity schema.
TOGETHER = {11: 9, 12: 11, 13: 12, 14: 13}
# Who, the role in the group their key belongs to, and whether it worked until now.
WHO = {
    "live": ("as_group", True),
    "under": ("as_umbrella", True),  # in a group under the umbrella group
    "off": ("as_off", True),  # the role is off: it may be switched on again
    "left": ("as_group", False),  # no longer in the group
    "ended": ("as_ended", False),
    "past": ("as_past", False),
}


def _older(path: Path, identity: int) -> Path:
    """A database of when groups were there, with this many steps of the identity schema. All of
    ``WHO`` have the role directly too, with a key, an app and requests through a group."""
    with closing_core(path / "new") as new:
        upto = {"identity": identity, "permissions": TOGETHER[identity]}
        schemas = [
            replace(s, migrations=_before(s).migrations[: upto.get(s.name)])
            for s in new.store.schemas
        ]
    data = path / "data"
    with Store(data / "mvd.db", schemas) as store, store.transaction() as conn:

        def add(table: str, **row: object) -> None:
            marks = ", ".join("?" for _ in row)
            sql = f"INSERT INTO {table} ({', '.join(row)}) VALUES ({marks})"
            conn.execute(sql, tuple(row.values()))

        made = {"created_by": "person:person-a", "created_at": AT}
        for role in ("r_on", "r_off"):
            add("role", id=role, name=role.replace("_", "-"), active=int(role == "r_on"), **made)
            add(
                "holder_grant",
                id=f"hg_{role}",
                role=role,
                pattern=READ,
                granted_by="person:person-a",
                granted_at=AT,
            )
        for group, kind in (("grp_a", "group"), ("grp_in", "group"), ("grp_u", "umbrella")):
            add("principal_group", id=group, name=group.replace("_", "-"), kind=kind, **made)
        add("umbrella_member", umbrella="grp_u", grp="grp_in", added_by="x", added_at=AT)
        for one, role, group, ends, ended in (
            ("as_group", "r_on", "grp_a", None, None),
            ("as_umbrella", "r_on", "grp_u", LATER, None),
            ("as_off", "r_off", "grp_a", None, None),
            ("as_ended", "r_on", "grp_a", None, AT),
            ("as_past", "r_on", "grp_a", AT, None),
        ):
            add("assignment", id=one, role=role, grp=group, ends_at=ends, ended_at=ended, **made)
        for name, (through, _) in WHO.items():
            who = f"p_{name}"
            add("principal", id=who, name=f"agent-{name}", kind="agent", active=1, created_at=AT)
            if name != "left":
                group = "grp_in" if name == "under" else "grp_a"
                add("group_member", grp=group, principal=who, added_by="x", added_at=AT)
            role = "r_off" if name == "off" else "r_on"
            ends = SOONER if name == "under" else None
            add("assignment", id=f"a_{name}", role=role, principal=who, ends_at=ends, **made)
            add(
                "token",
                id=f"t_{name}",
                principal=who,
                hash=digest(f"mvd_{name}"),
                label="key",
                created_at=AT,
                assignment=through,
            )
            add(
                "oauth_grant",
                id=f"og_{name}",
                client="c",
                principal=who,
                assignment=through,
                resource="r",
                refresh_hash=name,
                expires_at=LATER,
                **made,
            )
            add("oauth_access", hash=name, grant_id=f"og_{name}", expires_at=LATER)
            asked: dict[str, object] = {
                "principal": who,
                "assignment": through,
                "actor": f"agent:agent-{name}",
                "action": READ,
                "digest": "d",
                "summary": "s",
                "created_at": AT,
                "expires_at": LATER,
            }
            for table, short in (("approval", "ap"), ("proposal", "pr")):
                for status in ("pending", "approved"):
                    add(table, id=f"{short}_{name}_{status}", status=status, **asked)
        # Asked for by itself; approved in a role of the group: by who has it, and by who left.
        asked["assignment"] = None
        for name in ("live", "left"):
            add(
                "proposal",
                **{**asked, "id": f"by_{name}", "status": "approved"},
                decider=f"p_{name}",
                decider_assignment="as_group",
            )
        if identity >= 13:
            for subject in ("as_group", "a_live"):
                add("idle", subject=subject, kind="role", who="p_live", days=30)
    return data


def _take_out(data: Path) -> None:
    has_idle = bool(_rows(data, "SELECT 1 FROM sqlite_master WHERE name = 'idle'"))
    with closing(sqlite3.connect(data / "mvd.db")) as conn:
        try:
            conn.executescript(_the_way_out()[0])
            if has_idle:
                conn.executescript(_the_way_out()[1])
        finally:
            conn.rollback()  # as ``sqlite3 -bail`` leaves it


def test_both_languages_give_the_same_sql() -> None:
    assert _the_way_out("groups.md") == _the_way_out("groups.nl.md")


@pytest.mark.parametrize("identity", TOGETHER)
def test_the_way_out_moves_what_worked_and_revives_nothing(tmp_path: Path, identity: int) -> None:
    data = _older(tmp_path, identity)
    _take_out(data)
    assert _rows(data, "PRAGMA foreign_key_check") == []
    if identity >= 13:
        assert _rows(data, "SELECT subject FROM idle") == [("a_live",)]
    with closing_core(data) as core:
        core.roles.set_role_active("r_off", True, by=_admin(core))
        for name, (_, worked) in WHO.items():
            who = core.identities.authenticate(f"mvd_{name}")
            assert (who is not None) is worked, name
            if who is not None:
                assert who.assignment == f"a_{name}"
                assert core.permissions.allowed(who, READ)
                assert not core.permissions.allowed(who, WRITE)
    for name, (_, worked) in WHO.items():
        [(revoked, role)] = _rows(
            data, f"SELECT revoked_at IS NOT NULL, assignment FROM token WHERE id = 't_{name}'"
        )
        assert (revoked, role) == ((0, f"a_{name}") if worked else (1, None)), name
        [(revoked, refresh)] = _rows(
            data,
            f"SELECT revoked_at IS NOT NULL, refresh_hash FROM oauth_grant WHERE id = 'og_{name}'",
        )
        assert (revoked, refresh) == ((0, name) if worked else (1, None)), name
        access = _rows(data, f"SELECT 1 FROM oauth_access WHERE grant_id = 'og_{name}'")
        assert bool(access) is worked
        for table, short in (("approval", "ap"), ("proposal", "pr")):
            found = _rows(
                data,
                f"SELECT status, assignment FROM {table} WHERE id LIKE '{short}_{name}_%'"
                " ORDER BY id",
            )
            kept = [("approved", f"a_{name}"), ("pending", f"a_{name}")]
            assert found == (kept if worked else [("rejected", None)] * 2), (table, name)
    assert _rows(
        data, "SELECT id, status, decider_assignment FROM proposal WHERE id LIKE 'by_%' ORDER BY id"
    ) == [("by_left", "rejected", None), ("by_live", "approved", "a_live")]


@pytest.mark.parametrize("identity", [11, 14])
@pytest.mark.parametrize(
    "change",
    [
        "UPDATE assignment SET ended_at = created_at WHERE id = 'a_live'",
        "UPDATE assignment SET ends_at = created_at WHERE id = 'a_live'",
        "UPDATE assignment SET ends_at = NULL WHERE id = 'a_under'",
    ],
    ids=["ended", "past its end", "longer than the group has it"],
)
@pytest.mark.parametrize("only", ["token", "oauth_grant", "approval", "proposal"])
def test_the_way_out_stops_when_the_role_is_not_there_directly(
    tmp_path: Path, identity: int, change: str, only: str
) -> None:
    data = _older(tmp_path, identity)
    others = [t for t in ("token", "oauth_grant", "approval", "proposal") if t != only]
    _run(data, "DELETE FROM oauth_access", *(f"DELETE FROM {t}" for t in others), change)
    before = _all(data)
    with pytest.raises(sqlite3.IntegrityError, match=r"NOT NULL constraint failed: moved\.new"):
        _take_out(data)
    assert _all(data) == before
