"""Tasks and boards: storage (ADR 0015 sections A and B).

A task has a number (shown as ``T-42``), a board, a title, a text, one of four fixed
statuses, an owner (a principal or a role, or nobody), and a version number. Every
change is a new version that is kept for ever; undo puts an earlier one back as a new
version. A task is never deleted. The order within a column is not part of a version.

Text is data written by someone else: it never grants anything and never goes into the
audit log (numbers, field names and lengths only).

This module holds no permission logic: :mod:`mvd.tasks` checks every call through
:meth:`Core.perform` and passes the board it checked, and a change is refused when the task
has moved to another board meanwhile.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from mvd.core.identity import GROUPS_LEFT, Principal
from mvd.core.storage import Migration, Schema, Store, utc_now

ESTATE = "estate"
STATUSES = ("todo", "doing", "waiting", "done")
OPEN = STATUSES[:3]
OUTCOMES = ("done", "refused", "dropped")
PRIORITIES = ("normal", "high")
OWNER_KINDS = ("principal", "role")
LINK_KINDS = (
    "conversation",
    "message",
    "case",
    "incident",
    "page",
    "resource",
    "approval",
    "url",
)

MAX_TITLE = 200
MAX_TEXT = 8_000
MAX_NOTE = 1_000
MAX_WAITING = 200
MAX_LABEL = 40
MAX_LABELS = 10
MAX_LINKS = 20
MAX_REF = 500
MAX_COMMENT = 4_000
MAX_COMMENTS = 200
MAX_OPEN = 1_000
MAX_BOARDS = 50
LIST_LIMIT = 500
VERSIONS_SHOWN = 20
CLOSED_DAYS = 30
MAX_VERSION = 2**31

BOARD = re.compile(r"[a-z][a-z0-9_-]{0,39}")
_URL = re.compile(r"https?://[^\s<>\"']+")
# What an undo puts back; the rest of a task (number, maker, order) never changes by it.
CONTENT = ("title", "text", "owner_kind", "owner", "due", "priority", "labels", "links")
STATE = ("status", "outcome", "note", "waiting_on")

SCHEMA = Schema(
    "tasks",
    (
        Migration(
            1,
            "boards, tasks, versions and comments",
            (
                """CREATE TABLE task_board (
                    name        TEXT PRIMARY KEY,
                    title       TEXT NOT NULL,
                    labels      TEXT NOT NULL DEFAULT '{}',
                    created_at  TEXT NOT NULL,
                    created_by  TEXT NOT NULL,
                    archived_at TEXT
                ) STRICT""",
                "INSERT INTO task_board (name, title, created_at, created_by)"
                " VALUES ('estate', 'Estate', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'system:mvd')",
                """CREATE TABLE task (
                    number       INTEGER PRIMARY KEY AUTOINCREMENT,
                    board        TEXT NOT NULL REFERENCES task_board(name),
                    title        TEXT NOT NULL,
                    text         TEXT NOT NULL,
                    status       TEXT NOT NULL
                                 CHECK (status IN ('todo', 'doing', 'waiting', 'done')),
                    outcome      TEXT CHECK (outcome IN ('done', 'refused', 'dropped')),
                    note         TEXT NOT NULL DEFAULT '',
                    waiting_on   TEXT NOT NULL DEFAULT '',
                    owner_kind   TEXT CHECK (owner_kind IN ('principal', 'role', 'group')),
                    owner        TEXT,
                    due          TEXT,
                    priority     TEXT NOT NULL CHECK (priority IN ('normal', 'high')),
                    labels       TEXT NOT NULL,
                    links        TEXT NOT NULL,
                    position     INTEGER NOT NULL,
                    created_at   TEXT NOT NULL,
                    created_by   TEXT NOT NULL REFERENCES principal(id),
                    created_role TEXT,
                    updated_at   TEXT NOT NULL,
                    closed_at    TEXT,
                    version      INTEGER NOT NULL,
                    CHECK ((status = 'done') = (outcome IS NOT NULL)),
                    CHECK ((status = 'done') = (closed_at IS NOT NULL)),
                    CHECK ((owner IS NULL) = (owner_kind IS NULL))
                ) STRICT""",
                "CREATE INDEX task_by_board ON task (board, status, position)",
                "CREATE INDEX task_by_owner ON task (owner, status)",
                """CREATE TABLE task_version (
                    task     INTEGER NOT NULL REFERENCES task(number),
                    version  INTEGER NOT NULL,
                    at       TEXT NOT NULL,
                    author   TEXT NOT NULL REFERENCES principal(id),
                    role     TEXT,
                    via      TEXT,
                    change   TEXT NOT NULL,
                    fields   TEXT NOT NULL,
                    snapshot TEXT NOT NULL,
                    PRIMARY KEY (task, version)
                ) STRICT""",
                """CREATE TABLE task_comment (
                    id     TEXT PRIMARY KEY,
                    task   INTEGER NOT NULL REFERENCES task(number),
                    seq    INTEGER NOT NULL,
                    at     TEXT NOT NULL,
                    author TEXT NOT NULL REFERENCES principal(id),
                    role   TEXT,
                    via    TEXT,
                    board  TEXT NOT NULL,
                    text   TEXT NOT NULL,
                    UNIQUE (task, seq)
                ) STRICT""",
                # Kept for ever: tasks are never deleted, versions and comments never change.
                *(
                    f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table}"
                    f" BEGIN SELECT RAISE(ABORT, '{table} rows are kept'); END"
                    for table, verb in (
                        ("task", "DELETE"),
                        ("task_version", "DELETE"),
                        ("task_version", "UPDATE"),
                        ("task_comment", "DELETE"),
                        ("task_comment", "UPDATE"),
                    )
                ),
            ),
        ),
        Migration(
            2,
            "the due date an owner was told about",
            ("ALTER TABLE task ADD COLUMN due_told TEXT",),
        ),
        Migration(
            3,
            "tasks from conversations and from the register waiting",
            (
                # ADR 0015 decisions 12 and 13: the message or entry a task was made from.
                """CREATE TABLE task_source (
                    kind TEXT NOT NULL CHECK (kind IN ('message', 'waiting')),
                    ref  TEXT NOT NULL,
                    task INTEGER NOT NULL UNIQUE REFERENCES task(number),
                    PRIMARY KEY (kind, ref)
                ) STRICT""",
                # Who the entries of ``waiting`` wait on, set by ``mvd tasks import``; while
                # it is empty that register is an ordinary one.
                """CREATE TABLE task_waiting (
                    one   INTEGER PRIMARY KEY CHECK (one = 1),
                    owner TEXT NOT NULL REFERENCES principal(id)
                ) STRICT""",
            ),
        ),
        Migration(
            4,
            "no task of a group",
            # The table stays as it is: tasks are never deleted, so it is not made again.
            (),
            without=(("task", "owner_kind = 'group'"),),
            way_out=GROUPS_LEFT,
        ),
        Migration(
            5,
            "tasks for a message that was not read",
            (
                # MVD made these itself (ADR 0023 decision 6), to read this message.
                """CREATE TABLE task_missed (
                    task    INTEGER PRIMARY KEY REFERENCES task(number),
                    message TEXT NOT NULL
                ) STRICT""",
            ),
        ),
    ),
)


class TaskError(ValueError):
    """A request that cannot be done as asked."""


class NotFound(TaskError):
    """No such task or board, or one the caller may not read."""


class Conflict(TaskError):
    """The task changed since the version the request builds on, or is in the wrong state."""


class Full(Conflict):
    """No room for another open task."""


def board_scope(name: str) -> str:
    return f"board:{name}"


def check_board_name(value: object) -> str:
    if not isinstance(value, str) or not BOARD.fullmatch(value):
        raise TaskError(
            "a board name is 1 to 40 lower-case letters, digits, - or _, starting with a letter"
        )
    return value


def clean(value: object, what: str, limit: int, *, empty: bool = False, lines: bool = True) -> str:
    if not isinstance(value, str):
        raise TaskError(f"{what} is text")
    value = value.strip()
    if not value and not empty:
        raise TaskError(f"{what} is empty")
    if len(value) > limit:
        raise TaskError(f"{what} is longer than {limit} characters")
    allowed = "\n\t" if lines else ""
    if any((ord(c) < 32 and c not in allowed) or ord(c) == 127 for c in value):
        raise TaskError(f"{what} holds control characters")
    return value


def check_due(value: object) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise TaskError("a due date is YYYY-MM-DD")


def check_labels(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, str) or len(value) > MAX_LABELS:
        raise TaskError(f"labels is a list of at most {MAX_LABELS}")
    labels = list(dict.fromkeys(clean(v, "a label", MAX_LABEL, lines=False) for v in value))
    if any("," in label for label in labels):
        raise TaskError("a label holds no comma")  # the page separates labels with one
    return labels


def check_links(value: object) -> list[dict[str, str]]:
    """Typed references, kind and id only: what a link points at stays where it is."""
    if not isinstance(value, Sequence) or isinstance(value, str) or len(value) > MAX_LINKS:
        raise TaskError(f"links is a list of at most {MAX_LINKS}")
    out: list[dict[str, str]] = []
    for link in value:
        if not isinstance(link, Mapping) or set(link) != {"kind", "ref"}:
            raise TaskError("a link has a kind and a ref")
        if link["kind"] not in LINK_KINDS:
            raise TaskError(f"a link kind is one of {', '.join(LINK_KINDS)}")
        ref = clean(link["ref"], "a link", MAX_REF, lines=False)
        if link["kind"] == "url" and not _URL.fullmatch(ref):
            raise TaskError("a url link starts with https:// or http://")
        entry = {"kind": str(link["kind"]), "ref": ref}
        if entry not in out:
            out.append(entry)
    return out


def check_link_filter(value: object) -> tuple[str, str | None]:
    """``case`` for every task with a link of that kind, ``case:<id>`` for one thing."""
    if not isinstance(value, str) or len(value) > MAX_REF:
        raise TaskError("link is a kind, or kind:ref")
    kind, _, ref = value.partition(":")
    return check_choice(kind, "a link kind", LINK_KINDS), ref or None


def check_choice(value: object, what: str, choices: Collection[str]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise TaskError(f"{what} is one of {', '.join(choices)}")
    return value


@dataclass(frozen=True)
class Board:
    name: str
    title: str
    labels: dict[str, str]
    archived: bool

    @property
    def scope(self) -> str:
        return board_scope(self.name)

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "labels": self.labels,
            "archived": self.archived,
        }


@dataclass(frozen=True)
class Task:
    number: int
    board: str
    title: str
    text: str
    status: str
    outcome: str | None
    note: str
    waiting_on: str
    owner_kind: str | None
    owner: str | None
    due: str | None
    priority: str
    labels: list[str]
    links: list[dict[str, str]]
    position: int
    created_at: str
    created_by: str
    created_role: str | None
    updated_at: str
    closed_at: str | None
    version: int

    @property
    def id(self) -> str:
        return f"T-{self.number}"

    @property
    def scope(self) -> str:
        return board_scope(self.board)

    def snapshot(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in ("board", *CONTENT, *STATE)}


_COLUMNS = (
    "number, board, title, text, status, outcome, note, waiting_on, owner_kind, owner, due,"
    " priority, labels, links, position, created_at, created_by, created_role, updated_at,"
    " closed_at, version"
)


def _task(row: sqlite3.Row | tuple[Any, ...]) -> Task:
    values = list(row)
    values[12] = json.loads(values[12])
    values[13] = json.loads(values[13])
    return Task(*values)


def _board(row: sqlite3.Row | tuple[Any, ...]) -> Board:
    return Board(str(row[0]), str(row[1]), json.loads(str(row[2])), row[3] is not None)


def acting_for(who: Principal) -> str | None:
    """Who really acts when someone acts for a person (an instruction or a standing order):
    the history names it next to that person."""
    if who.standing is not None:
        return who.standing.agent_actor
    return who.via


def parse_id(value: object) -> int:
    """``T-42`` or ``42``; anything else is no task."""
    if isinstance(value, str) and (m := re.fullmatch(r"(?:[Tt]-)?([1-9]\d{0,11})", value)):
        return int(m.group(1))
    raise NotFound("no such task")


class Tasks:
    def __init__(self, store: Store) -> None:
        self._store = store

    def open_of(self, principals: Collection[str]) -> int:
        """How many open tasks belong to one of these."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT owner FROM task WHERE status <> 'done' AND owner_kind = 'principal'"
            ).fetchall()
        return sum(str(r[0]) in principals for r in rows)

    # -- boards -------------------------------------------------------------

    def boards(self) -> list[Board]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT name, title, labels, archived_at FROM task_board"
                " ORDER BY name <> 'estate', title, name"
            ).fetchall()
        return [_board(r) for r in rows]

    def board(self, name: str) -> Board:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT name, title, labels, archived_at FROM task_board WHERE name = ?", (name,)
            ).fetchone()
        if row is None:
            raise NotFound("no such board")
        return _board(row)

    def add_board(self, who: Principal, name: str, title: object, labels: object) -> Board:
        clean_title = clean(title, "the title", MAX_TITLE, lines=False)
        clean_labels = _column_labels(labels)
        with self._store.unit() as conn:
            (count,) = conn.execute("SELECT count(*) FROM task_board").fetchone()
            if count >= MAX_BOARDS:
                raise Conflict(f"there are {MAX_BOARDS} boards already")
            try:
                conn.execute(
                    "INSERT INTO task_board (name, title, labels, created_at, created_by)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (name, clean_title, json.dumps(clean_labels), utc_now(), who.id),
                )
            except sqlite3.IntegrityError:
                raise Conflict("a board with this name exists already") from None
        return self.board(name)

    def change_board(
        self, name: str, *, title: object = None, labels: object = None, archived: object = None
    ) -> Board:
        with self._store.unit() as conn:
            now = self.board(name)
            new_title = now.title if title is None else clean(title, "the title", MAX_TITLE)
            new_labels = now.labels if labels is None else _column_labels(labels)
            if archived is not None and not isinstance(archived, bool):
                raise TaskError("archived is true or false")
            if archived and not now.archived:
                if name == ESTATE:
                    raise TaskError("the estate board is always there")
                if self._open_count(conn, name):
                    raise Conflict("close or move the open tasks on this board first")
            conn.execute(
                "UPDATE task_board SET title = ?, labels = ? WHERE name = ?",
                (new_title, json.dumps(new_labels), name),
            )
            if archived is not None and archived != now.archived:
                conn.execute(
                    "UPDATE task_board SET archived_at = ? WHERE name = ?",
                    (utc_now() if archived else None, name),
                )
        return self.board(name)

    # -- reading ------------------------------------------------------------

    def get(self, number: int) -> Task:
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM task WHERE number = ?",  # noqa: S608 (constant)
                (number,),
            ).fetchone()
        if row is None:
            raise NotFound("no such task")
        return _task(row)

    def find(
        self,
        boards: Collection[str],
        *,
        owners: Collection[tuple[str, str]] | None = None,
        unowned: bool = False,
        status: str | None = None,
        label: str | None = None,
        due_before: str | None = None,
        query: str | None = None,
        link: tuple[str, str | None] | None = None,
        old: bool = False,
        limit: int = LIST_LIMIT,
    ) -> list[Task]:
        """Tasks on ``boards``: open ones in the order of their column, then closed ones,
        newest first. Tasks closed more than 30 days ago only with ``old``."""
        if not boards or (owners is not None and not owners):
            return []
        where = [f"board IN ({','.join('?' * len(boards))})"]
        values: list[Any] = [*boards]
        if owners is not None:
            where.append("(" + " OR ".join(["(owner_kind = ? AND owner = ?)"] * len(owners)) + ")")
            values += [v for pair in owners for v in pair]
        if unowned:
            where.append("owner IS NULL")
        if status is not None:
            where.append("status = ?")
            values.append(status)
        if due_before is not None:
            where.append("due IS NOT NULL AND due < ?")
            values.append(due_before)
        if label is not None:
            where.append("EXISTS (SELECT 1 FROM json_each(task.labels) WHERE value = ?)")
            values.append(label)
        if link is not None:
            where.append(
                "EXISTS (SELECT 1 FROM json_each(task.links) WHERE value ->> 'kind' = ?"
                " AND (? IS NULL OR value ->> 'ref' = ?))"
            )
            values += [link[0], link[1], link[1]]
        if query:
            like = "%" + re.sub(r"([\\%_])", r"\\\1", query) + "%"
            where.append("(title LIKE ? ESCAPE '\\' OR text LIKE ? ESCAPE '\\')")
            values += [like, like]
        if not old:
            cut = datetime.now(UTC) - timedelta(days=CLOSED_DAYS)
            where.append("(closed_at IS NULL OR closed_at > ?)")
            values.append(cut.isoformat(timespec="seconds"))
        order = " ".join(f"WHEN '{s}' THEN {i}" for i, s in enumerate(STATUSES))
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM task WHERE {' AND '.join(where)}"  # noqa: S608 (placeholders only)
                f" ORDER BY CASE status {order} END, closed_at DESC, position, number LIMIT ?",
                (*values, limit),
            ).fetchall()
        return [_task(r) for r in rows]

    def linked(self, links: Collection[tuple[str, str]]) -> list[Task]:
        """Every task, on any board, with a link to one of these (kind and ref)."""
        if not links:
            return []
        one = (
            "EXISTS (SELECT 1 FROM json_each(task.links) WHERE value ->> 'kind' = ?"
            " AND value ->> 'ref' = ?)"
        )
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM task WHERE {' OR '.join([one] * len(links))}"  # noqa: S608 (placeholders only)
                " ORDER BY number",
                [v for link in links for v in link],
            ).fetchall()
        return [_task(r) for r in rows]

    def comments(self, number: int) -> list[dict[str, Any]]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT c.id, c.at, c.author, p.name, c.role, c.via, c.board, c.text"
                " FROM task_comment c"
                " JOIN principal p ON p.id = c.author WHERE c.task = ? ORDER BY c.seq",
                (number,),
            ).fetchall()
        keys = ("id", "at", "author", "author_name", "role", "via", "board", "text")
        return [dict(zip(keys, r, strict=True)) for r in rows]

    def versions(self, number: int, limit: int = VERSIONS_SHOWN) -> list[dict[str, Any]]:
        """The newest versions first: who changed what, and the task as it was then."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT v.version, v.at, v.author, p.name, v.role, v.via, v.change, v.fields,"
                " v.snapshot"
                " FROM task_version v JOIN principal p ON p.id = v.author"
                " WHERE v.task = ? ORDER BY v.version DESC LIMIT ?",
                (number, limit),
            ).fetchall()
        keys = ("version", "at", "author", "author_name", "role", "via", "change")
        return [
            {
                **dict(zip(keys, r[:7], strict=True)),
                "fields": json.loads(str(r[7])),
                "task": json.loads(str(r[8])),
            }
            for r in rows
        ]

    def changes(self, number: int) -> list[tuple[str, str, str | None, bool]]:
        """Of every version, oldest first: when, by whom, as which role, and whether it set the
        status."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT at, author, role, fields FROM task_version WHERE task = ? ORDER BY version",
                (number,),
            ).fetchall()
        return [(str(at), str(who), role, "status" in json.loads(f)) for at, who, role, f in rows]

    def snapshot(self, number: int, version: object) -> dict[str, Any]:
        if not isinstance(version, int) or isinstance(version, bool):
            raise TaskError("a version is a whole number")
        if not 1 <= version <= MAX_VERSION:
            raise TaskError("this task has no such version")
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT snapshot FROM task_version WHERE task = ? AND version = ?",
                (number, version),
            ).fetchone()
        if row is None:
            raise TaskError("this task has no such version")
        found: dict[str, Any] = json.loads(str(row[0]))
        return found

    def sourced(self, kind: str, ref: str) -> int | None:
        """The number of the task made from a message or a register entry."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT task FROM task_source WHERE kind = ? AND ref = ?", (kind, ref)
            ).fetchone()
        return None if row is None else int(row[0])

    def source(self, number: int) -> tuple[str, str] | None:
        """The message or register entry a task was made from, as its kind and reference."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT kind, ref FROM task_source WHERE task = ?", (number,)
            ).fetchone()
        return None if row is None else (str(row[0]), str(row[1]))

    def missed(self, number: int) -> str | None:
        """The message this task is there to read, when MVD made it for one that was missed."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT message FROM task_missed WHERE task = ?", (number,)
            ).fetchone()
        return None if row is None else str(row[0])

    def waiting_owner(self) -> str | None:
        """Who the entries of ``waiting`` wait on; None until the register was imported."""
        with self._store.reading() as conn:
            row = conn.execute("SELECT owner FROM task_waiting").fetchone()
        return None if row is None else str(row[0])

    # -- changing -----------------------------------------------------------

    def add(
        self,
        who: Principal,
        board: str,
        fields: Mapping[str, Any],
        *,
        source: tuple[str, str] | None = None,
        missed: str | None = None,
    ) -> Task:
        """A new task at the bottom of ``todo``. ``fields`` were checked by the caller.
        ``missed``: MVD makes it, for ``who`` to read this message."""
        with self._store.unit() as conn:
            self._room(conn, board)
            now = utc_now()
            row = conn.execute(
                "INSERT INTO task (board, title, text, status, owner_kind, owner, due, priority,"
                " labels, links, position, created_at, created_by, created_role, updated_at,"
                " version) VALUES (?, ?, ?, 'todo', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)"
                " RETURNING number",
                (
                    board,
                    fields["title"],
                    fields["text"],
                    fields["owner_kind"],
                    fields["owner"],
                    fields["due"],
                    fields["priority"],
                    json.dumps(fields["labels"], ensure_ascii=False),
                    json.dumps(fields["links"], ensure_ascii=False),
                    self.bottom(conn, board, "todo"),
                    now,
                    who.id,
                    who.role,
                    now,
                ),
            ).fetchone()
            task = self.get(int(row[0]))
            if source is not None:
                conn.execute(
                    "INSERT INTO task_source (kind, ref, task) VALUES (?, ?, ?)",
                    (*source, task.number),
                )
            if missed is not None:
                conn.execute(
                    "INSERT INTO task_missed (task, message) VALUES (?, ?)", (task.number, missed)
                )
            self._record(conn, who, task, "created" if missed is None else "missed", [])
        return task

    def change(
        self,
        who: Principal,
        task: Task,
        fields: Mapping[str, Any],
        change: str,
        *,
        version: int | None = None,
    ) -> Task:
        """Put ``fields`` (snapshot names, checked by the caller) on the task as a new
        version. ``task`` is the task as the caller checked it: refused when it moved to
        another board or changed status since, or when ``version`` is not the current one."""
        with self._store.unit() as conn:
            now = self.get(task.number)
            if version is not None and version != now.version:
                raise Conflict(f"the task is at version {now.version} now")
            if (now.board, now.status) != (task.board, task.status):
                raise Conflict("the task changed meanwhile")
            old = now.snapshot()
            changed = {k: v for k, v in fields.items() if old[k] != v}
            if not changed:
                return now
            board = changed.get("board", now.board)
            status = changed.get("status", now.status)
            opened = status != "done" and now.status == "done"
            if board != now.board or opened:
                self._room(conn, board, count=status != "done")
            at = utc_now()
            columns: dict[str, Any] = {
                k: json.dumps(v, ensure_ascii=False) if k in ("labels", "links") else v
                for k, v in changed.items()
            }
            if board != now.board or status != now.status:
                columns["position"] = self.bottom(conn, board, status)
            if status != now.status and "done" in (status, now.status):
                columns["closed_at"] = at if status == "done" else None
            columns["updated_at"] = at
            columns["version"] = now.version + 1
            conn.execute(
                f"UPDATE task SET {', '.join(f'{k} = ?' for k in columns)} WHERE number = ?",  # noqa: S608 (fixed column names)
                (*columns.values(), now.number),
            )
            done = self.get(now.number)
            self._record(conn, who, done, change, sorted(changed))
        return done

    def due_untold(self, day: str) -> list[int]:
        """The open tasks due on ``day`` whose owner was not told yet."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT number FROM task WHERE due = ? AND status <> 'done'"
                " AND owner IS NOT NULL AND due_told IS NOT due ORDER BY number",
                (day,),
            ).fetchall()
        return [int(r[0]) for r in rows]

    def due_told(self, number: int, day: str) -> bool:
        """Mark that the owner knows the task is due on ``day``; False when that was marked
        already, or the task is closed or no longer due then. No version: it says nothing
        about the task itself."""
        with self._store.unit() as conn:
            done = conn.execute(
                "UPDATE task SET due_told = due WHERE number = ? AND due = ?"
                " AND status <> 'done' AND due_told IS NOT due",
                (number, day),
            )
            return done.rowcount == 1

    def place(self, number: int, before: int | None) -> None:
        """Put an open task in its column above task ``before``, or at the bottom. The
        order is not a version: it says nothing about the task itself."""
        with self._store.unit() as conn:
            task = self.get(number)
            if task.status == "done":
                raise TaskError("closed tasks have no order")
            order = [
                int(r[0])
                for r in conn.execute(
                    "SELECT number FROM task WHERE board = ? AND status = ? AND number <> ?"
                    " ORDER BY position, number",
                    (task.board, task.status, number),
                )
            ]
            if before is None:
                order.append(number)
            elif before in order:
                order.insert(order.index(before), number)
            else:
                raise TaskError("before names an open task in the same column")
            conn.executemany(
                "UPDATE task SET position = ? WHERE number = ?",
                [(i, n) for i, n in enumerate(order, 1)],
            )

    def comment(self, who: Principal, task: Task, text: object) -> dict[str, Any]:
        body = clean(text, "a comment", MAX_COMMENT)
        with self._store.unit() as conn:
            if self.get(task.number).board != task.board:
                raise Conflict("the task changed meanwhile")
            (count,) = conn.execute(
                "SELECT count(*) FROM task_comment WHERE task = ?", (task.number,)
            ).fetchone()
            if count >= MAX_COMMENTS:
                raise Conflict(f"a task holds at most {MAX_COMMENTS} comments")
            conn.execute(
                "INSERT INTO task_comment (id, task, seq, at, author, role, via, board, text)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "tc_" + secrets.token_hex(8),
                    task.number,
                    count + 1,
                    utc_now(),
                    who.id,
                    who.role,
                    acting_for(who),
                    task.board,
                    body,
                ),
            )
            return self.comments(task.number)[-1]

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _open_count(conn: sqlite3.Connection, board: str) -> int:
        (count,) = conn.execute(
            "SELECT count(*) FROM task WHERE board = ? AND status <> 'done'", (board,)
        ).fetchone()
        return int(count)

    def _room(self, conn: sqlite3.Connection, board: str, *, count: bool = True) -> None:
        if self.board(board).archived:
            raise Conflict("this board is archived")
        if count and self._open_count(conn, board) >= MAX_OPEN:
            raise Full(f"a board holds at most {MAX_OPEN} open tasks")

    @staticmethod
    def bottom(conn: sqlite3.Connection, board: str, status: str) -> int:
        (last,) = conn.execute(
            "SELECT COALESCE(MAX(position), 0) FROM task WHERE board = ? AND status = ?",
            (board, status),
        ).fetchone()
        return int(last) + 1

    @staticmethod
    def _record(
        conn: sqlite3.Connection, who: Principal, task: Task, change: str, fields: Sequence[str]
    ) -> None:
        conn.execute(
            "INSERT INTO task_version (task, version, at, author, role, via, change, fields,"
            " snapshot) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task.number,
                task.version,
                task.updated_at,
                who.id,
                who.role,
                acting_for(who),
                change,
                json.dumps(list(fields)),
                json.dumps(task.snapshot(), ensure_ascii=False),
            ),
        )


def _column_labels(value: object) -> dict[str, str]:
    """Own names for the four columns; a column without one keeps the translated name."""
    if value is None:
        return {}
    if not isinstance(value, Mapping) or not set(value) <= set(STATUSES):
        raise TaskError(f"labels names columns: {', '.join(STATUSES)}")
    cleaned = {
        k: clean(v, "a column label", MAX_LABEL, empty=True, lines=False) for k, v in value.items()
    }
    return {k: v for k, v in cleaned.items() if v}
