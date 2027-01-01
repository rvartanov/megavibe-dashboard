"""Who is acting: principals (people and agents) and their bearer tokens.

A principal is a person or an agent. People sign in with passkeys or a token and
then use a browser session (``sessions``, ``passkeys``); agents, scripts and MCP
clients use bearer tokens.

Tokens carry 256 bits of randomness, so a plain SHA-256 digest is enough to
store them: there is nothing to brute-force. The digest is the same one the
hub stores, so a hub token imported as its digest keeps working unchanged
(ADR 0001, transparent migration). New tokens get the ``mvd_`` prefix so a
leaked one is easy to find with secret scanners; verification does not
depend on the prefix.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from mvd.core import choices, idle
from mvd.core.ends import End, stored
from mvd.core.i18n import LANGUAGES, catalogue
from mvd.core.storage import Migration, Schema, Store, utc_now

log = logging.getLogger(__name__)

TOKEN_PREFIX = "mvd_"  # noqa: S105 (a prefix, not a secret)
MAX_TOKEN_LENGTH = 200
DEFAULT_TOKEN_DAYS = 90
MAX_TOKEN_DAYS = 3650
# A secret address is the key itself: a year at most (ADR 0028 decision 9).
ADDRESS_DAYS, MAX_ADDRESS_DAYS = 30, 365
ACTOR_ROLES_MAX = 600  # characters of extra role names in an audit actor
SEEN_SECONDS = 60  # a visit is written at most this often
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,47}")
DISPLAY_NAME_MAX = 48
# What the pages call MVD, its command line, the reader and nobody, and how they start the name
# of a role or a group: never the display name of an agent or a role.
RESERVED_TEXTS = (
    "actor.system",
    "actor.operator",
    "log.about.principal.some",
    "tasks.owner.me",
    "tasks.unowned",
)
RESERVED_FIRST = frozenset({"role", "rol", "group", "groep"})
# Letters of European languages that are no plain letter with an accent.
WHOLE_LETTERS = frozenset("ßæøœłđþð")
# Characters that look the same in many fonts count as one: I, l and 1, and O and 0.
LOOK_ALIKE = str.maketrans("l10", "iio")

# Why a database that still has a group is not migrated: a right would go unseen.
GROUPS_LEFT = (
    "This database still has groups that hold rights ({found}), and this version of MVD has none"
    " any more. Nothing was changed. Go back to the version before, see with `mvd rights plan`"
    " what each group gives and to whom, give that to the members or to a role, take the groups"
    " out as docs/migration/groups.md says, and update again."
)

SCHEMA = Schema(
    "identity",
    (
        Migration(
            1,
            "principals and tokens",
            (
                """CREATE TABLE principal (
                    id         TEXT PRIMARY KEY,
                    name       TEXT NOT NULL UNIQUE,
                    kind       TEXT NOT NULL CHECK (kind IN ('person', 'agent')),
                    active     INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                    created_at TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE token (
                    id          TEXT PRIMARY KEY,
                    principal   TEXT NOT NULL REFERENCES principal(id),
                    hash        TEXT NOT NULL UNIQUE,
                    label       TEXT NOT NULL,
                    created_at  TEXT NOT NULL,
                    expires_at  TEXT,
                    revoked_at  TEXT,
                    patterns    TEXT,
                    scope       TEXT
                ) STRICT""",
            ),
        ),
        Migration(
            2,
            "roles, groups and assignments",
            (
                # ADR 0003: a role is a job, filled by entities through assignments.
                """CREATE TABLE role (
                    id          TEXT PRIMARY KEY,
                    name        TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL DEFAULT '',
                    active      INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                    created_by  TEXT NOT NULL,
                    created_at  TEXT NOT NULL
                ) STRICT""",
                # A group holds principals; an umbrella group holds groups. One level only.
                """CREATE TABLE principal_group (
                    id         TEXT PRIMARY KEY,
                    name       TEXT NOT NULL UNIQUE,
                    kind       TEXT NOT NULL CHECK (kind IN ('group', 'umbrella')),
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE group_member (
                    grp       TEXT NOT NULL REFERENCES principal_group(id),
                    principal TEXT NOT NULL REFERENCES principal(id),
                    added_by  TEXT NOT NULL,
                    added_at  TEXT NOT NULL,
                    PRIMARY KEY (grp, principal)
                ) STRICT""",
                """CREATE TABLE umbrella_member (
                    umbrella TEXT NOT NULL REFERENCES principal_group(id),
                    grp      TEXT NOT NULL REFERENCES principal_group(id),
                    added_by TEXT NOT NULL,
                    added_at TEXT NOT NULL,
                    PRIMARY KEY (umbrella, grp)
                ) STRICT""",
                """CREATE TABLE assignment (
                    id         TEXT PRIMARY KEY,
                    role       TEXT NOT NULL REFERENCES role(id),
                    principal  TEXT REFERENCES principal(id),
                    grp        TEXT REFERENCES principal_group(id),
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    ends_at    TEXT,
                    ended_at   TEXT,
                    CHECK ((principal IS NULL) <> (grp IS NULL))
                ) STRICT""",
                "CREATE INDEX assignment_by_role ON assignment (role)",
                "CREATE INDEX assignment_by_principal ON assignment (principal)",
                "CREATE INDEX assignment_by_group ON assignment (grp)",
                "CREATE INDEX group_member_by_principal ON group_member (principal)",
                "CREATE INDEX umbrella_member_by_group ON umbrella_member (grp)",
                # Nesting stays one level deep, also for writes outside this code.
                """CREATE TRIGGER group_member_kind BEFORE INSERT ON group_member
                    WHEN (SELECT kind FROM principal_group WHERE id = NEW.grp) <> 'group'
                    BEGIN SELECT RAISE(ABORT, 'only a plain group holds principals'); END""",
                """CREATE TRIGGER umbrella_member_kind BEFORE INSERT ON umbrella_member
                    WHEN (SELECT kind FROM principal_group WHERE id = NEW.umbrella) <> 'umbrella'
                      OR (SELECT kind FROM principal_group WHERE id = NEW.grp) <> 'group'
                    BEGIN SELECT RAISE(ABORT, 'an umbrella group holds plain groups'); END""",
                """CREATE TRIGGER group_kind_fixed
                    BEFORE UPDATE OF kind ON principal_group
                    BEGIN SELECT RAISE(ABORT, 'a group keeps its kind'); END""",
                # The principal id of whoever created a principal: an assignment
                # never goes to one's own creation.
                "ALTER TABLE principal ADD COLUMN created_by TEXT",
                # A token bound to an assignment acts as that one role, nothing else.
                "ALTER TABLE token ADD COLUMN assignment TEXT REFERENCES assignment(id)",
            ),
        ),
        Migration(
            3,
            "secret URLs",
            (
                # How a token is presented (ADR 0003 decision 9): as a bearer header, or as
                # a secret MCP address for clients that take only a URL. Neither works as
                # the other, so a token meant for a header never ends up in a URL or a log.
                "ALTER TABLE token ADD COLUMN via TEXT NOT NULL DEFAULT 'bearer'"
                " CHECK (via IN ('bearer', 'url'))",
            ),
        ),
        Migration(
            4,
            "token renewal",
            (
                # The token that replaced this one (issue #101): a token is renewed once.
                "ALTER TABLE token ADD COLUMN replaced_by TEXT",
            ),
        ),
        Migration(
            5,
            "last seen",
            (
                # When the principal last made an authenticated call or visit (written at
                # most once a minute). Empty: not since this was recorded.
                "ALTER TABLE principal ADD COLUMN last_seen_at TEXT",
            ),
        ),
        Migration(
            6,
            "objects that moved out of a token's scope",
            (
                # A JSON list of scopes the token keeps next to its own, one per object that
                # was moved elsewhere while the token reached it (ADR 0012), or NULL.
                "ALTER TABLE token ADD COLUMN also TEXT",
            ),
        ),
        Migration(
            7,
            "aliases of roles and connections of agents",
            (
                # A role is named after its job; the alias is a second name it answers to,
                # such as that of the agent that fills it (ADR 0003 decision 19).
                "ALTER TABLE role ADD COLUMN alias TEXT",
                "CREATE UNIQUE INDEX role_alias ON role (alias) WHERE alias IS NOT NULL",
                # A name a role once had stays its own: a machine's policy or a service may still
                # mean that role by it.
                """CREATE TABLE role_past_name (
                    name TEXT PRIMARY KEY,
                    role TEXT NOT NULL REFERENCES role(id)
                ) STRICT""",
                # The agent this one is a connection of. A connection keeps its own keys,
                # roles and name in the log; people see and choose the agent.
                "ALTER TABLE principal ADD COLUMN connection_of TEXT REFERENCES principal(id)",
                "CREATE INDEX principal_connection ON principal (connection_of)",
            ),
        ),
        Migration(
            8,
            "display names of agents and roles",
            (
                # What people read instead of the name in lists, tasks and the log. Keys, scopes,
                # policies and the record itself keep the name.
                "ALTER TABLE principal ADD COLUMN display_name TEXT",
                "ALTER TABLE role ADD COLUMN display_name TEXT",
            ),
        ),
        Migration(
            9,
            "what a role is told",
            (
                # How to work in this role: read by whoever fills it (``mvd_whoami``), written
                # by whoever manages roles. It says how, it never grants anything.
                "ALTER TABLE role ADD COLUMN briefing TEXT NOT NULL DEFAULT ''",
            ),
        ),
        Migration(
            10,
            "removed agents",
            (
                # What an agent wrote stays under its name, so its row stays, for good and
                # without anything it could do (``mvd.core.removal``). The name is never free
                # again: the record, policies of machines and ``created_by`` go by it.
                "ALTER TABLE principal ADD COLUMN removed_at TEXT",
                """CREATE TRIGGER principal_removed BEFORE UPDATE ON principal
                    WHEN NEW.removed_at IS NOT NULL AND (NEW.active <> 0 OR NEW.kind <> 'agent'
                      OR NEW.connection_of IS NOT NULL)
                    BEGIN SELECT RAISE(ABORT, 'a removed agent stays removed'); END""",
                """CREATE TRIGGER principal_removed_stays BEFORE UPDATE ON principal
                    WHEN OLD.removed_at IS NOT NULL AND (NEW.removed_at IS NOT OLD.removed_at
                      OR NEW.id <> OLD.id OR NEW.name <> OLD.name
                      OR NEW.display_name IS NOT OLD.display_name)
                    BEGIN SELECT RAISE(ABORT, 'a removed agent stays removed'); END""",
                """CREATE TRIGGER principal_removed_name BEFORE DELETE ON principal
                    WHEN OLD.removed_at IS NOT NULL
                    BEGIN SELECT RAISE(ABORT, 'the name of a removed agent stays taken'); END""",
                """CREATE TRIGGER token_of_removed BEFORE INSERT ON token
                    WHEN (SELECT removed_at FROM principal WHERE id = NEW.principal) IS NOT NULL
                    BEGIN SELECT RAISE(ABORT, 'a removed agent gets no token'); END""",
                """CREATE TRIGGER assignment_of_removed BEFORE INSERT ON assignment
                    WHEN (SELECT removed_at FROM principal WHERE id = NEW.principal) IS NOT NULL
                    BEGIN SELECT RAISE(ABORT, 'a removed agent gets no role'); END""",
                """CREATE TRIGGER group_member_removed BEFORE INSERT ON group_member
                    WHEN (SELECT removed_at FROM principal WHERE id = NEW.principal) IS NOT NULL
                    BEGIN SELECT RAISE(ABORT, 'a removed agent joins no group'); END""",
            ),
        ),
        Migration(
            11,
            "AI or program",
            (
                # What an agent is (ADR 0028 decision 1): where it stands on the page. It gives no
                # right. NULL: nobody said it yet.
                "ALTER TABLE principal ADD COLUMN sort TEXT CHECK (sort IN ('ai', 'program'))",
            ),
        ),
        Migration(
            12,
            "roles that count beside single rights",
            (
                # 1: the role also counts for whoever signs in without a role (ADR 0028 decision
                # 3). What was given before this stays as it was (decision 22): 0, until a yes.
                "ALTER TABLE assignment ADD COLUMN adds_up INTEGER NOT NULL DEFAULT 1"
                " CHECK (adds_up IN (0, 1))",
                "UPDATE assignment SET adds_up = 0",
            ),
        ),
        Migration(13, "what stops after days without use", idle.TABLES),
        Migration(
            14,
            "when a key was last used",
            # NULL: no use seen since MVD keeps it, not that there was none.
            ("ALTER TABLE token ADD COLUMN last_used_at TEXT",),
        ),
        Migration(
            15,
            "no groups that hold rights",
            (
                # A role does this (ADR 0028 decisions 6 and 20). ``assignment`` is made again,
                # because SQLite drops no column that a CHECK names. Its rows come back under its
                # own name, so that what refers to them is whole again at the end.
                "PRAGMA defer_foreign_keys = ON",
                "CREATE TABLE assignment_kept AS SELECT id, role, principal, created_by,"
                " created_at, ends_at, ended_at, adds_up FROM assignment ORDER BY rowid",
                "DROP TABLE assignment",
                """CREATE TABLE assignment (
                    id         TEXT PRIMARY KEY,
                    role       TEXT NOT NULL REFERENCES role(id),
                    principal  TEXT NOT NULL REFERENCES principal(id),
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    ends_at    TEXT,
                    ended_at   TEXT,
                    adds_up    INTEGER NOT NULL DEFAULT 1 CHECK (adds_up IN (0, 1))
                ) STRICT""",
                "INSERT INTO assignment (id, role, principal, created_by, created_at, ends_at,"
                " ended_at, adds_up) SELECT id, role, principal, created_by, created_at, ends_at,"
                " ended_at, adds_up FROM assignment_kept ORDER BY rowid",
                "DROP TABLE assignment_kept",
                "CREATE INDEX assignment_by_role ON assignment (role)",
                "CREATE INDEX assignment_by_principal ON assignment (principal)",
                """CREATE TRIGGER assignment_of_removed BEFORE INSERT ON assignment
                    WHEN (SELECT removed_at FROM principal WHERE id = NEW.principal) IS NOT NULL
                    BEGIN SELECT RAISE(ABORT, 'a removed agent gets no role'); END""",
                "DROP TABLE umbrella_member",
                "DROP TABLE group_member",
                "DROP TABLE principal_group",
            ),
            without=(
                ("principal_group", "1"),
                ("group_member", "1"),
                ("umbrella_member", "1"),
                ("assignment", "grp IS NOT NULL"),
            ),
            way_out=GROUPS_LEFT,
        ),
        Migration(16, "what each connection was given to see", choices.TABLES),
    ),
)


VIAS = ("bearer", "url")
# A machine's own agent signs in under this name (``mvd.system.machines.principal_name``).
MACHINE = "machine."
FOR_MACHINES = "a name that starts with machine. is for a machine that MVD manages"


class Kind(StrEnum):
    PERSON = "person"
    AGENT = "agent"


class Sort(StrEnum):
    """What a :attr:`Kind.AGENT` is. A machine is told by its name."""

    AI = "ai"
    PROGRAM = "program"


@dataclass(frozen=True)
class Restriction:
    """What one token may do, within its principal's rights: action patterns
    and an optional scope. A token without a restriction acts as its principal.

    ``also`` are single objects that moved out of ``scope`` while the token reached them
    (:mod:`mvd.core.moves`): it keeps those, and nothing else at their new place."""

    patterns: tuple[str, ...]
    scope: str | None = None
    also: tuple[str, ...] = ()


@dataclass(frozen=True)
class Standing:
    """A role acting for a person under that person's standing order (plan step 0b)."""

    order: str
    agent: str  # the id of the agent entity that acts
    agent_actor: str  # how that agent is named in the audit log
    actions: tuple[str, ...]


@dataclass(frozen=True)
class Principal:
    id: str
    name: str
    kind: Kind
    active: bool
    # Set when the principal acts through a restricted token.
    restriction: Restriction | None = None
    # Set when the principal acts as a role through a token bound to an
    # assignment (ADR 0003 decision 2): the assignment id and the role's name.
    assignment: str | None = None
    role: str | None = None
    # Acting as a role, the names of every role the principal fills directly right now
    # (plan step 0c): the token's own role first, then the others. Their grants add up;
    # each still ends with its own assignment.
    roles: tuple[str, ...] = ()
    # Set when someone acts for this person on the person's own instruction (ADR 0003
    # decision 18, ADR 0004 decision 6): who acts and which instruction, as the audit names
    # it. Such a principal carries the person's rights, never acts as the person themselves
    # (it has a restriction), and sees risky actions in mode ``approve``.
    via: str | None = None
    # Set when a role acts for this person under the person's standing order (plan step 0b):
    # only the order's actions, each in mode ``report`` at least, never touching the agent.
    standing: Standing | None = None
    # The token or the OAuth connection the principal came in with (its id, never the token), so
    # that work that waits can end when that is taken back (``Core.way_in_revoked``). None for
    # another sign-in.
    token: str | None = field(default=None, compare=False)
    # What the connection it came in with was given to see, when a person chose that (ADR 0027
    # decision 33, :mod:`mvd.core.choices`): every check of a right asks it. None: no choice.
    chosen: frozenset[str] | None = None
    # On a remembered device whose sign-in no longer counts as strong (see ``sessions``): the
    # person is signed in, but a risky action asks for the passkey first (``Core.perform``).
    lapsed: bool = field(default=False, compare=False)
    # Set when this principal may do no more than another one may as well (ADR 0023 decision 3:
    # what the Concierge looks up for a person stays within its own role): every check asks both,
    # on the same object.
    within: Principal | None = None
    # Actions that wait for a person's approval for this principal, whatever mode its grants give
    # (ADR 0023 decision 5: what the Concierge starts by itself). It never adds a right.
    asks: frozenset[str] = frozenset()
    # Acting as a role, whether its single rights count as well (ADR 0028 decision 3). Only a
    # sign-in sets it. Everything that narrows somebody to a role leaves it out, so a decision or
    # a signed token that rests on one role never leans on more.
    adds: bool = False

    @property
    def actor(self) -> str:
        """How the principal is named in the audit log."""
        own = f"{self.kind.value}:{self.name}"
        if self.standing is not None:
            return f"{self.standing.agent_actor} for {own} order={self.standing.order}"
        if self.via is not None:
            return f"{self.via} on behalf of {own}"
        if self.role is None:
            return own
        # Other roles the connection fills add their grants; the audit names them too.
        # Bounded, so the actor stays within the audit's text limit however many roles.
        others = [r for r in self.roles if r != self.role]
        named: list[str] = []
        for r in others:
            if sum(len(n) + 6 for n in named) + len(r) + 6 > ACTOR_ROLES_MAX:
                break
            named.append(r)
        also = f" with role:{',role:'.join(named)}" if named else ""
        if len(named) < len(others):
            also += f" +{len(others) - len(named)} more"
        return f"role:{self.role} via {own}{also}"


class IdentityError(ValueError):
    """A name or token request is not acceptable."""


class NameTakenError(IdentityError):
    """The name belongs to someone else, or did: a removed agent keeps its name."""

    code = "name_taken"

    def __init__(self, name: str) -> None:
        super().__init__(f"name already in use: {name!r}")
        self.about = {"name": name}


def clean_display_name(text: str | None) -> str | None:
    """A display name as it is stored, or None for none: Latin letters (with accents), digits,
    single spaces and ``. & -``. No letter of another script that looks like a Latin one,
    nothing invisible, and never words the pages use for someone else."""
    shown = " ".join(unicodedata.normalize("NFKC", text or "").split())
    if not shown:
        return None
    if len(shown) > DISPLAY_NAME_MAX:
        raise IdentityError(f"a display name has at most {DISPLAY_NAME_MAX} characters")
    if not shown[0].isalnum() or not all(
        c in " .&-0123456789"
        or c.lower() in WHOLE_LETTERS
        or re.fullmatch("[A-Za-z]", unicodedata.normalize("NFKD", c)[0])
        for c in shown
    ):
        raise IdentityError("a display name has Latin letters, digits, spaces and . & -")
    taken = (texts[key] for texts in map(catalogue, LANGUAGES) for key in RESERVED_TEXTS)
    if re.split("[ .&-]", shown.casefold())[0] in RESERVED_FIRST or any(
        same_name(shown, t) for t in taken
    ):
        raise IdentityError(f"the pages use {shown!r} for something else")
    return shown


def _bare(name: str) -> str:
    parts = unicodedata.normalize("NFKD", name.casefold())
    return "".join(c for c in parts if c.isalnum()).translate(LOOK_ALIKE)


def same_name(one: str, other: str) -> bool:
    """Whether a reader could take two names for the same: capitals, accents, spaces,
    punctuation and characters that look alike do not tell them apart."""
    return _bare(one) == _bare(other)


def role_names(conn: sqlite3.Connection, but: str = "") -> list[str]:
    """What every role is called: name, alias and display name, and what it was called before:
    it may take that name again."""
    rows = conn.execute("SELECT name, alias, display_name FROM role WHERE id <> ?", (but,))
    past = conn.execute("SELECT name FROM role_past_name WHERE role <> ?", (but,))
    return [str(n) for row in (*rows, *past) for n in row if n]


def lifetime(days: int | None, via: str) -> int:
    """How long a new key or secret address lasts when nobody said it."""
    return days or (ADDRESS_DAYS if via == "url" else DEFAULT_TOKEN_DAYS)


def key_end(days: int | End, via: str) -> datetime | None:
    """When a key or a secret address stops that gets this end now; None for never."""
    most = MAX_ADDRESS_DAYS if via == "url" else MAX_TOKEN_DAYS
    if isinstance(days, int):
        if not 1 <= days <= most:
            raise IdentityError(f"a token lasts between 1 and {most} days")
        days = End(days=days)
    moment = days.moment()
    if moment is None:
        if via == "url":
            raise IdentityError("a secret address always has an end")
        return None
    try:
        stored(moment)
    except ValueError as exc:
        raise IdentityError(str(exc)) from None
    if moment > datetime.now(UTC) + timedelta(days=most):
        raise IdentityError(f"a token lasts between 1 and {most} days")
    return moment


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _row(row: sqlite3.Row | tuple[object, ...]) -> Principal:
    return Principal(str(row[0]), str(row[1]), Kind(str(row[2])), bool(row[3]))


def _not_past(value: object) -> bool:
    if value is None:
        return True
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return False
    # A time without a zone cannot be compared safely: treat it as past.
    return when.tzinfo is not None and when > datetime.now(UTC)


def direct_roles(
    conn: sqlite3.Connection, principal_id: str, *, adding: bool = False
) -> list[tuple[str, str, str]]:
    """``(assignment_id, role_id, role_name)`` of every live assignment that gives the
    principal a role, oldest first. ``adding``: only those that also count without acting as
    a role."""
    rows = conn.execute(
        "SELECT a.id, r.id, r.name, a.ends_at FROM assignment a JOIN role r ON r.id = a.role"
        " WHERE a.principal = ? AND a.ended_at IS NULL AND r.active = 1 AND a.adds_up >= ?"
        " ORDER BY a.created_at, a.id",
        (principal_id, int(adding)),
    ).fetchall()
    return [(str(r[0]), str(r[1]), str(r[2])) for r in rows if _not_past(r[3])]


def acting_roles(conn: sqlite3.Connection, principal: Principal, role: str) -> tuple[str, ...]:
    """The role names a principal acting as ``role`` carries: that one first, then the
    other roles it fills directly."""
    others = [name for _, _, name in direct_roles(conn, principal.id) if name != role]
    return (role, *dict.fromkeys(others))


def live_assignment(
    conn: sqlite3.Connection, assignment_id: str, principal_id: str
) -> tuple[str, str] | None:
    """``(role_id, role_name)`` while the assignment still gives the principal its role.

    It must not be ended or past its end, its role must be active, and the
    principal must be its assignee. Checked at every request, so ending any of
    these stops the role at once (ADR 0003 decision 4).
    """
    row = conn.execute(
        "SELECT r.id, r.name, a.ends_at FROM assignment a"
        " JOIN role r ON r.id = a.role"
        " WHERE a.id = ? AND a.principal = ? AND a.ended_at IS NULL AND r.active = 1",
        (assignment_id, principal_id),
    ).fetchone()
    if row is None or not _not_past(row[2]):
        return None
    return str(row[0]), str(row[1])


class Identities:
    """Principals and tokens in one store."""

    def __init__(self, store: Store) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the identity schema")
        self._store = store

    def add(
        self,
        name: str,
        kind: Kind,
        *,
        created_by: str | None = None,
        sort: Sort | None = None,
        beside_role: bool = False,
        machine: bool = False,
    ) -> Principal:
        """A new principal. ``created_by`` is the id of the principal who made it. A name is
        used once over everybody and every role (ADR 0028 decision 2); with ``beside_role`` a
        role may have it too: for MVD's own agent and for names that an import brings. A name
        that starts with ``machine.`` is only for a ``machine`` that enrols here."""
        if not NAME.fullmatch(name):
            raise IdentityError(f"invalid name: {name!r}")
        if created_by is not None and not machine and name.startswith(MACHINE):
            raise IdentityError(FOR_MACHINES)
        principal = Principal("p_" + secrets.token_hex(8), name, kind, True)
        try:
            with self._store.transaction() as conn:
                shown = list(self._displayed(conn).values())
                if not beside_role:
                    shown += role_names(conn)
                elif kind is Kind.PERSON:  # a role is never shown under a person's name
                    rows = conn.execute("SELECT display_name FROM role WHERE display_name <> ''")
                    shown += [str(row[0]) for row in rows]
                if any(same_name(name, other) for other in shown):
                    raise NameTakenError(name)
                conn.execute(
                    "INSERT INTO principal (id, name, kind, created_at, created_by, sort)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (principal.id, name, kind.value, utc_now(), created_by, sort),
                )
        except sqlite3.IntegrityError:
            raise NameTakenError(name) from None
        return principal

    def check_free(self, name: str) -> None:
        """Raise when a new agent cannot have this name (:meth:`add`)."""
        if name.startswith(MACHINE):
            raise IdentityError(FOR_MACHINES)
        with self._store.reading() as conn:
            shown = [*self._displayed(conn).values(), *role_names(conn)]
        if self.by_name(name) is not None or any(same_name(name, other) for other in shown):
            raise NameTakenError(name)

    def get(self, principal_id: str) -> Principal | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, name, kind, active FROM principal WHERE id = ?", (principal_id,)
            ).fetchone()
        return _row(row) if row else None

    def by_name(self, name: str) -> Principal | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, name, kind, active FROM principal WHERE name = ?", (name,)
            ).fetchone()
        return _row(row) if row else None

    def present(self, principal_id: str) -> Principal | None:
        """:meth:`get` for something that is about to happen to a principal: a removed agent
        is not there. ``get`` and :meth:`by_name` still find it: for the name under what it
        wrote, and because its name stays taken."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, name, kind, active FROM principal WHERE id = ? AND removed_at IS NULL",
                (principal_id,),
            ).fetchone()
        return _row(row) if row else None

    def all(self, *, removed: bool = False) -> list[Principal]:
        """Everyone there is; with ``removed`` also the removed agents, for names under what
        was written and for the names that are taken."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, name, kind, active FROM principal WHERE ? OR removed_at IS NULL"
                " ORDER BY name",
                (int(removed),),
            )
            return [_row(r) for r in rows]

    def created_by(self, principal_id: str) -> str | None:
        """The id of the principal who created a principal, if recorded."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT created_by FROM principal WHERE id = ?", (principal_id,)
            ).fetchone()
        return str(row[0]) if row and row[0] is not None else None

    # -- display names (ADR 0003 decision 20) -------------------------------

    @staticmethod
    def _displayed(conn: sqlite3.Connection) -> dict[str, str]:
        rows = conn.execute(
            "SELECT id, display_name FROM principal WHERE display_name IS NOT NULL"
        ).fetchall()
        return {str(r[0]): str(r[1]) for r in rows}

    def display_names(self) -> dict[str, str]:
        """``{principal id: display name}`` of the agents that have one."""
        with self._store.reading() as conn:
            return self._displayed(conn)

    def set_display_name(self, principal_id: str, text: str | None) -> str | None:
        """What people read instead of an agent's name; None or empty: the name itself. It is
        never the name or display name of another person or agent, so nobody is taken for
        another, and no new one is the name of a role (ADR 0028 decision 2)."""
        shown = clean_display_name(text)
        with self._store.unit() as conn:
            one = self.present(principal_id)
            if one is None or one.kind is not Kind.AGENT or one.name.startswith(MACHINE):
                raise IdentityError("only an agent has a display name")
            if shown is not None:
                taken = {p.id: p.name for p in self.all(removed=True)}
                for names in (taken, self._displayed(conn)):
                    if any(same_name(shown, n) for i, n in names.items() if i != one.id):
                        raise NameTakenError(shown)
                if shown != self._displayed(conn).get(one.id) and any(
                    same_name(shown, n) for n in role_names(conn)
                ):
                    raise NameTakenError(shown)
            conn.execute(
                "UPDATE principal SET display_name = ? WHERE id = ?", (shown, principal_id)
            )
        return shown

    # -- AI or program (ADR 0028 decision 1) --------------------------------

    def sorts(self) -> dict[str, Sort]:
        """``{principal id: AI or program}`` of the agents of whom somebody said it."""
        with self._store.reading() as conn:
            rows = conn.execute("SELECT id, sort FROM principal WHERE sort IS NOT NULL").fetchall()
        return {str(r[0]): Sort(str(r[1])) for r in rows}

    def set_sort(self, principal_id: str, sort: Sort) -> None:
        """Say that an agent is an AI or a program. No right changes; a person and a machine
        never change sort."""
        with self._store.unit() as conn:
            one = self.present(principal_id)
            if one is None or one.kind is not Kind.AGENT or one.name.startswith(MACHINE):
                raise IdentityError("only an AI or a program changes sort")
            conn.execute("UPDATE principal SET sort = ? WHERE id = ?", (sort.value, principal_id))

    def former_connections(self) -> dict[str, str]:
        """``{agent: the one it was a connection of}``, from before every agent stood by itself
        (ADR 0028 decision 10). Kept for looking back; nothing sets it any more, and it gives
        nobody a right or a task."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, connection_of FROM principal WHERE connection_of IS NOT NULL"
            ).fetchall()
        return {str(r[0]): str(r[1]) for r in rows}

    def seen(self, principal_id: str) -> None:
        """The principal made an authenticated call or visit; written once a minute. Best
        effort: a database busy with another writer never fails the call itself."""
        self._stamp("principal", "last_seen_at", principal_id)

    def used(self, token_id: str) -> None:
        """Somebody came in with this key, or with a browser session it started; kept as
        :meth:`seen` keeps a visit, for any key, whoever it is of and whatever its end."""
        self._stamp("token", "last_used_at", token_id)

    def uses_since(self) -> str:
        """When MVD began to keep the use of keys (migration 14)."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT applied_at FROM mvd_schema WHERE schema_name = ? AND version = 14",
                (SCHEMA.name,),
            ).fetchone()
        return str(row[0]) if row else ""

    def _stamp(self, table: str, column: str, ident: str) -> None:
        now = datetime.now(UTC)
        cutoff = (now - timedelta(seconds=SEEN_SECONDS)).isoformat(timespec="microseconds")
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {column} FROM {table} WHERE id = ?",  # noqa: S608 (constants)
                (ident,),
            ).fetchone()
        if row is None or (row[0] is not None and str(row[0]) > cutoff):
            return
        try:
            with self._store.quiet() as conn:
                conn.execute(
                    f"UPDATE {table} SET {column} = ? WHERE id = ?",  # noqa: S608 (constants)
                    (now.isoformat(timespec="microseconds"), ident),
                )
        except sqlite3.OperationalError as exc:
            log.warning("%s not written: %s", column, exc)

    def times(self) -> dict[str, tuple[str, str | None]]:
        """``{principal id: (created_at, last_seen_at)}`` of every principal."""
        with self._store.reading() as conn:
            rows = conn.execute("SELECT id, created_at, last_seen_at FROM principal").fetchall()
        return {str(r[0]): (str(r[1]), str(r[2]) if r[2] is not None else None) for r in rows}

    def set_active(self, principal_id: str, active: bool) -> None:
        with self._store.unit() as conn:
            if active and self.present(principal_id) is None:
                raise IdentityError("unknown principal")
            conn.execute(
                "UPDATE principal SET active = ? WHERE id = ?", (int(active), principal_id)
            )

    # -- tokens -----------------------------------------------------------

    def issue_token(
        self,
        principal_id: str,
        label: str,
        days: int | End = DEFAULT_TOKEN_DAYS,
        restriction: Restriction | None = None,
        assignment: str | None = None,
        via: str = "bearer",
    ) -> tuple[str, str]:
        """A new token for an active principal: ``(token_id, token)``.

        The token is returned once and never stored. ``days``: how many, or another end.
        With ``assignment`` the token acts as that assignment's role only; the
        assignment must currently give the principal its role.
        """
        expires = key_end(days, via)
        principal = self.get(principal_id)
        if principal is None or not principal.active:
            raise IdentityError("tokens are only issued to active principals")
        if assignment is not None:
            with self._store.reading() as conn:
                if live_assignment(conn, assignment, principal_id) is None:
                    raise IdentityError("the assignment does not give this principal a role")
        token = new_token()
        with self._store.unit() as conn:
            token_id = self.import_token_hash(
                principal_id,
                token_hash(token),
                label,
                expires,
                restriction=restriction,
                assignment=assignment,
                via=via,
            )
            if isinstance(days, End) and days.unused_days is not None:
                self._stops_unused(conn, principal, token_id, expires, days.unused_days)
        return token_id, token

    @staticmethod
    def _stops_unused(
        conn: sqlite3.Connection,
        who: Principal,
        token_id: str,
        last: datetime | None,
        days: int | None,
    ) -> str | None:
        """Store how long a key lasts and whether it stops without use; the end it has now."""
        if days is not None and idle.stays(conn, who.id):
            raise IdentityError(idle.STAYS)
        until = idle.keep(conn, "key", token_id, who.id, stored(last), days)
        conn.execute("UPDATE token SET expires_at = ? WHERE id = ?", (until, token_id))
        return until

    def import_token_hash(
        self,
        principal_id: str,
        digest: str,
        label: str,
        expires_at: datetime | None,
        revoked_at: datetime | None = None,
        restriction: Restriction | None = None,
        assignment: str | None = None,
        via: str = "bearer",
    ) -> str:
        """Store a token by its SHA-256 digest, keeping its expiry and revocation.

        Used by migrations (the hub stores the same digest), so an imported token
        keeps exactly the life and reach it had: its expiry, revocation and, with
        ``restriction``, the actions and scope it was limited to. Times must
        carry a time zone.
        """
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise IdentityError("a token digest is 64 lowercase hex characters")
        if not label or len(label) > 100:
            raise IdentityError("a token needs a label of at most 100 characters")
        if via not in VIAS:
            raise IdentityError("a token is presented as a bearer header or a secret URL")
        for value in (expires_at, revoked_at):
            if value is not None and value.tzinfo is None:
                raise IdentityError("token times need a time zone")

        def iso(value: datetime | None) -> str | None:
            return value.astimezone(UTC).isoformat(timespec="seconds") if value else None

        token_id = "t_" + secrets.token_hex(8)
        try:
            with self._store.transaction() as conn:
                conn.execute(
                    "INSERT INTO token (id, principal, hash, label, created_at, expires_at,"
                    " revoked_at, patterns, scope, assignment, via)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        token_id,
                        principal_id,
                        digest,
                        label,
                        utc_now(),
                        iso(expires_at),
                        iso(revoked_at),
                        json.dumps(list(restriction.patterns)) if restriction else None,
                        restriction.scope if restriction else None,
                        assignment,
                        via,
                    ),
                )
        except sqlite3.IntegrityError:
            raise IdentityError("unknown principal, assignment or duplicate token") from None
        return token_id

    def tokens(self, principal_id: str) -> list[dict[str, str | None]]:
        """The tokens of a principal, without their digests."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, label, created_at, expires_at, revoked_at, via, assignment,"
                " replaced_by, last_used_at FROM token WHERE principal = ? ORDER BY created_at",
                (principal_id,),
            ).fetchall()
        keys = (
            "id",
            "label",
            "created_at",
            "expires_at",
            "revoked_at",
            "via",
            "assignment",
            "replaced_by",
            "last_used_at",
        )
        return [dict(zip(keys, row, strict=True)) for row in rows]

    def rotate_token(
        self,
        token_id: str,
        *,
        grace: timedelta,
        days: int | End | None = None,
        without_role: bool = False,
    ) -> tuple[str, str, datetime | None]:
        """Renew a valid token: ``(new_id, new_token, new_expiry)``.

        The new token keeps everything that decides what the old one could do: its
        principal, restriction, assignment and how it is presented, and its label. It lasts
        ``days``. Without that it keeps the end of the old one (ADR 0028 decision 29), or an end
        would mean nothing. The old token stops
        after ``grace`` (zero stops it now), so an agent can switch over without a gap. A
        revoked or expired token, a blocked principal or an ended assignment renews nothing,
        and neither does one that was replaced before: it may have leaked. One transaction:
        two renewals of the same token cannot both succeed.
        """
        if grace < timedelta(0):
            raise IdentityError("the grace period cannot be negative")
        now = datetime.now(UTC)
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT p.id, p.name, p.kind, p.active, t.hash, t.expires_at, t.revoked_at, t.id,"
                " t.patterns, t.scope, t.assignment, t.also, t.label, t.via"
                " FROM token t JOIN principal p ON p.id = t.principal WHERE t.id = ?",
                (token_id,),
            ).fetchone()
            if row is None or _live(conn, row, token_id) is None:
                raise IdentityError("only a valid token can be renewed")
            if row[10] is None and not without_role:
                # A key without a role never makes its own successor; a person replaces it.
                raise IdentityError("only the token of a role connection can be renewed")
            old_expires = datetime.fromisoformat(str(row[5])) if row[5] is not None else None
            expires = old_expires if days is None else key_end(days, str(row[13]))
            # Mark the old token first: a second renewal of it is refused (the conditional
            # update makes the check and the change one step).
            stop = now + grace
            if old_expires is not None and old_expires < stop:
                stop = old_expires
            new_id = "t_" + secrets.token_hex(8)
            changed = conn.execute(
                "UPDATE token SET expires_at = ?, replaced_by = ? WHERE id = ?"
                " AND revoked_at IS NULL AND replaced_by IS NULL",
                (stop.isoformat(timespec="seconds"), new_id, token_id),
            ).rowcount
            if not changed:
                raise IdentityError("this token was already renewed or revoked")
            token = new_token()
            conn.execute(
                "INSERT INTO token (id, principal, hash, label, created_at, expires_at,"
                " revoked_at, patterns, scope, assignment, also, via)"
                " VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)",
                (
                    new_id,
                    str(row[0]),
                    token_hash(token),
                    str(row[12]),
                    utc_now(),
                    expires.isoformat(timespec="seconds") if expires is not None else None,
                    row[8],
                    row[9],
                    row[10],
                    row[11],
                    str(row[13]),
                ),
            )
            idle.hand_on(conn, token_id, new_id if days is None else None)
            choices.hand_on(conn, token_id, new_id)
            if isinstance(days, End) and days.unused_days is not None:
                owner = Principal(str(row[0]), str(row[1]), Kind(str(row[2])), bool(row[3]))
                until = self._stops_unused(conn, owner, new_id, expires, days.unused_days)
                expires = datetime.fromisoformat(until) if until is not None else None
        return new_id, token, expires

    def set_token_end(self, token_id: str, end: End) -> datetime | None:
        """Let a key or a secret address end at another moment, also one that ended. Never one
        that was revoked or replaced: it may have leaked."""
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT via, principal FROM token WHERE id = ? AND revoked_at IS NULL"
                " AND replaced_by IS NULL",
                (token_id,),
            ).fetchone()
            who = self.get(str(row[1])) if row is not None else None
            if row is None or who is None:
                raise IdentityError("this token was already renewed or revoked")
            expires = key_end(end, str(row[0]))
            until = self._stops_unused(conn, who, token_id, expires, end.unused_days)
            # What it replaced may still work for a while: never past this end.
            old = conn.execute("SELECT id FROM token WHERE replaced_by = ?", (token_id,)).fetchone()
            while old is not None and until is not None:
                conn.execute(
                    "UPDATE token SET expires_at = min(expires_at, ?) WHERE id = ?",
                    (until, str(old[0])),
                )
                old = conn.execute(
                    "SELECT id FROM token WHERE replaced_by = ?", (str(old[0]),)
                ).fetchone()
        return datetime.fromisoformat(until) if until is not None else None

    def unused(self, principal_id: str) -> dict[str, idle.Idle]:
        """What of somebody stops after days without use, by the id of the way in, the giving of
        a role or the single right."""
        with self._store.reading() as conn:
            return idle.of(conn, principal_id)

    def agent_token_ends(self) -> list[tuple[str, str, datetime]]:
        """For every active agent with a token that was not revoked: ``(principal id, name,
        end)``, where end is the latest expiry among those tokens (in the past when they all
        ran out). Left out: who also has one without an end. A new end moves it; a watcher
        warns when it comes close."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT p.id, p.name, MAX(t.expires_at) FROM principal p"
                " JOIN token t ON t.principal = p.id"
                " WHERE p.kind = 'agent' AND p.active = 1 AND t.revoked_at IS NULL"
                " AND NOT EXISTS (SELECT 1 FROM token n WHERE n.principal = p.id"
                " AND n.revoked_at IS NULL AND n.expires_at IS NULL)"
                " GROUP BY p.id, p.name ORDER BY p.name"
            ).fetchall()
        return [(str(r[0]), str(r[1]), datetime.fromisoformat(str(r[2]))) for r in rows]

    def renewable_token(self, assignment_id: str) -> str | None:
        """The newest token on an assignment that can still be renewed: valid and not yet
        renewed. A token in its grace period (renewed, its successor newer or revoked)
        is still valid but not renewable, so it is skipped."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT p.id, p.name, p.kind, p.active, t.hash, t.expires_at, t.revoked_at, t.id,"
                " t.patterns, t.scope, t.assignment, t.also"
                " FROM token t JOIN principal p ON p.id = t.principal"
                " WHERE t.assignment = ? AND t.replaced_by IS NULL AND t.revoked_at IS NULL"
                " ORDER BY t.created_at DESC, t.rowid DESC",
                (assignment_id,),
            ).fetchall()
            for row in rows:
                if _live(conn, row, str(row[7])) is not None:
                    return str(row[7])
        return None

    def token_info(self, token_id: str) -> dict[str, str | None] | None:
        """Label, creation and expiry of one token (never its digest)."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, label, created_at, expires_at, revoked_at FROM token WHERE id = ?",
                (token_id,),
            ).fetchone()
        if row is None:
            return None
        keys = ("id", "label", "created_at", "expires_at", "revoked_at")
        return dict(zip(keys, row, strict=True))

    def token_assignment(self, token_id: str) -> str | None:
        """The assignment a token acts through, or None for one that acts as its principal."""
        with self._store.reading() as conn:
            row = conn.execute("SELECT assignment FROM token WHERE id = ?", (token_id,)).fetchone()
        return str(row[0]) if row and row[0] is not None else None

    def token_via(self, token_id: str) -> str:
        """How a token is presented: ``bearer`` or ``url``."""
        with self._store.reading() as conn:
            row = conn.execute("SELECT via FROM token WHERE id = ?", (token_id,)).fetchone()
        return str(row[0]) if row else VIAS[0]

    def token_kinds(self) -> dict[str, set[str]]:
        """``{principal id: ways}``: how each principal's working tokens are presented
        (``bearer``, ``url``), by the same rules as signing in with them."""
        found: dict[str, set[str]] = {}
        for _, via, _, who in self.working_tokens():
            found.setdefault(who.id, set()).add(via)
        return found

    def working_tokens(self) -> list[tuple[str, str, str, Principal]]:
        """``(id, how it is presented, label, principal)`` of every token that works now, by the
        rules of :meth:`lookup`."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT p.id, p.name, p.kind, p.active, t.hash, t.expires_at, t.revoked_at, t.id,"
                " t.patterns, t.scope, t.assignment, t.also, t.via, t.label"
                " FROM token t JOIN principal p ON p.id = t.principal"
                " WHERE t.revoked_at IS NULL ORDER BY p.name, t.created_at, t.id"
            ).fetchall()
            return [
                (live[0], str(row[12]), str(row[13]), live[1])
                for row in rows
                if (live := _live(conn, row, str(row[7]))) is not None
            ]

    def token_owner(self, token_id: str) -> str | None:
        with self._store.reading() as conn:
            row = conn.execute("SELECT principal FROM token WHERE id = ?", (token_id,)).fetchone()
        return str(row[0]) if row else None

    def replaced_by(self, token_id: str) -> list[str]:
        """The keys that this one took the place of, directly or through another; they can work
        for a while longer."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "WITH RECURSIVE line(id) AS (SELECT id FROM token WHERE replaced_by = ?"
                " UNION SELECT t.id FROM token t JOIN line ON t.replaced_by = line.id)"
                " SELECT id FROM line",
                (token_id,),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def revoke_with_successors(self, token_id: str) -> None:
        """Revoke a token and every one that took its place. For who knows a key by the id it
        first had, such as a service that brought it in."""
        with self._store.unit() as conn:
            conn.execute(
                "WITH RECURSIVE line(id) AS (SELECT ? UNION SELECT t.replaced_by FROM token t"
                " JOIN line ON t.id = line.id WHERE t.replaced_by IS NOT NULL)"
                " UPDATE token SET revoked_at = ? WHERE revoked_at IS NULL"
                " AND id IN (SELECT id FROM line)",
                (token_id, utc_now()),
            )

    def token_revoked(self, token_id: str) -> bool:
        """Whether a token was taken back (or is gone). One that only ran out, or was renewed,
        was not."""
        with self._store.reading() as conn:
            row = conn.execute("SELECT revoked_at FROM token WHERE id = ?", (token_id,)).fetchone()
        return row is None or row[0] is not None

    def revoke_token(self, token_id: str) -> bool:
        with self._store.transaction() as conn:
            changed = conn.execute(
                "UPDATE token SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (utc_now(), token_id),
            ).rowcount
        return changed > 0

    def authenticate(self, token: str, *, via: str = "bearer") -> Principal | None:
        """The active principal a token belongs to, or None. ``via`` is how it was
        presented; a token only works the way it was issued for."""
        found = self.lookup(token, via=via)
        if found is None:
            return None
        self.used(found[0])
        return found[1]

    def lookup(self, token: str, *, via: str = "bearer") -> tuple[str, Principal] | None:
        """``(token_id, principal)`` for a valid token of an active principal, or None."""
        if not token or len(token) > MAX_TOKEN_LENGTH:
            return None
        digest = token_hash(token)
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT p.id, p.name, p.kind, p.active, t.hash, t.expires_at, t.revoked_at, t.id,"
                " t.patterns, t.scope, t.assignment, t.also"
                " FROM token t JOIN principal p ON p.id = t.principal"
                " WHERE t.hash = ? AND t.via = ?",
                (digest, via),
            ).fetchone()
            if row is None or not hmac.compare_digest(str(row[4]), digest):
                return None
            return _live(conn, row, str(row[7]))

    def token_principal(self, token_id: str) -> tuple[Principal, datetime | None] | None:
        """The active principal of a token that is still valid, with the token's expiry.

        Browser sessions are bound to a token row and last no longer than it.
        """
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT p.id, p.name, p.kind, p.active, t.hash, t.expires_at, t.revoked_at, t.id,"
                " t.patterns, t.scope, t.assignment, t.also"
                " FROM token t JOIN principal p ON p.id = t.principal WHERE t.id = ?",
                (token_id,),
            ).fetchone()
            live = None if row is None else _live(conn, row, token_id)
        if live is None:
            return None
        expires = datetime.fromisoformat(str(row[5])) if row[5] is not None else None
        return live[1], expires


def _live(
    conn: sqlite3.Connection, row: sqlite3.Row | tuple[object, ...], token_id: str
) -> tuple[str, Principal] | None:
    """The token and principal of a joined row, unless revoked, expired or blocked.

    A token bound to an assignment is refused once that assignment no longer
    gives the principal its role.
    """
    expires, revoked = row[5], row[6]
    if revoked is not None:
        return None
    if expires is not None and not _not_past(expires):
        return None
    principal = replace(_row(row), token=token_id, chosen=choices.narrowed(conn, token_id))
    if not principal.active:
        return None
    if row[8] is not None:
        patterns = tuple(str(p) for p in json.loads(str(row[8])))
        scope = str(row[9]) if row[9] is not None else None
        also = tuple(str(x) for x in json.loads(str(row[11]))) if row[11] is not None else ()
        principal = replace(principal, restriction=Restriction(patterns, scope, also))
    if row[10] is not None:
        role = live_assignment(conn, str(row[10]), principal.id)
        if role is None:
            return None
        principal = replace(
            principal,
            assignment=str(row[10]),
            role=role[1],
            roles=acting_roles(conn, principal, role[1]),
            adds=True,
        )
    return (token_id, principal)
