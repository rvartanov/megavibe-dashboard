"""Groups that hold rights are gone (ADR 0028 decisions 6 and 20): a database without one is
migrated with every right as it was, one with a group is refused and stays as it was."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_rights_list import EN, READ, WRITE

from mvd import cli
from mvd.app import build_core, rights_list
from mvd.core.context import Core
from mvd.core.identity import Identities, Kind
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
    kept = [m for m in schema.migrations if not m.without]
    assert schema.migrations[: len(kept)] == tuple(kept)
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
        for template in templates:
            permissions.add_roles([template])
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
    objects = set(_rows(data, listed)) - {("table", "umbrella_member", "umbrella_member")}
    assert len(before[0]) == 2
    assert len(before[2]) == 2
    with closing_core(data):
        pass
    assert [_rows(data, sql) for sql in shown] == before
    assert _rows(data, "PRAGMA foreign_key_check") == []
    after = {r for r in _rows(data, listed) if "autoindex" not in r[1]}
    assert after == {r for r in objects if "autoindex" not in r[1]}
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


def _the_way_out(name: str) -> str:
    [sql] = re.findall(r"```sql\n(.*?)```", (DOCS / name).read_text(), re.S)
    return str(sql)


def _with_group(data: Path) -> None:
    """Both agents in a group that has the role; their keys work through the group."""
    _run(
        data,
        GROUP,
        f"INSERT INTO group_member SELECT 'grp_a', id, 'person-a', '{AT}' FROM principal"
        " WHERE kind = 'agent'",
        "INSERT INTO assignment (id, role, grp, created_by, created_at)"
        f" SELECT 'as_a', id, 'grp_a', 'person-a', '{AT}' FROM role WHERE name = 'role-a'",
        "INSERT INTO holder_grant (id, grp, pattern, granted_by, granted_at)"
        f" VALUES ('hg_a', 'grp_a', '{READ}', 'person-a', '{AT}')",
        "UPDATE token SET assignment = 'as_a'",
        "UPDATE task SET owner_kind = 'group', owner = 'grp_a'",
        "INSERT INTO dropbox_receiver VALUES ('scans', 'group', 'grp_a')",
    )


def test_the_documented_way_out_works(data: Path) -> None:
    tokens = _rows(data, "SELECT id, assignment FROM token ORDER BY id")
    _with_group(data)
    sql = _the_way_out("groups.md")
    assert sql == _the_way_out("groups.nl.md")
    with closing(sqlite3.connect(data / "mvd.db")) as conn:
        conn.executescript(sql)
    assert _rows(data, "SELECT id, assignment FROM token ORDER BY id") == tokens
    assert _rows(data, "PRAGMA foreign_key_check") == []
    with closing_core(data) as core:
        assert len(core.roles.roles()) == 1


def test_the_way_out_stops_when_somebody_would_lose_the_role(data: Path) -> None:
    _with_group(data)
    _run(
        data,
        "DELETE FROM assignment WHERE principal ="
        " (SELECT id FROM principal WHERE name = 'agent-a')",
    )
    before = _all(data)
    with closing(sqlite3.connect(data / "mvd.db")) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            conn.executescript(_the_way_out("groups.md"))
        conn.rollback()
    assert _all(data) == before
