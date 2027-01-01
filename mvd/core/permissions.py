"""The one permission model: role templates and grants over registered actions.

- A **role template** is a named set of action patterns (``monitoring.*``,
  ``docs.page.read``). Domains contribute templates for their own actions;
  core adds the cross-domain ones (``viewer``, ``admin``).
- A **grant** gives a principal either a role or a single action pattern,
  optionally limited to a **scope** (for example a secrets folder or one
  monitored service). A grant without a scope covers every object.
- A grant may list **exceptions**: sub-scopes inside its scope that it does not
  reach (read every secrets folder except ``vault:Private``). They only take away;
  nobody hands on a grant that reaches further than their own, exceptions included.
- The answer is deny unless some grant covers the action and the object.

``*.read`` covers read actions only. A ``risky`` action is covered only by a
pattern that names it exactly, never by ``*`` or ``domain.*``, so no template
or wildcard hands out risky actions by accident.

Nobody can grant more than they hold: every action a new grant covers must
already be allowed to the granter at the same or a wider scope, and nobody
grants to themselves. Only ``bootstrap`` (the first administrator, created by
``mvd init``) skips that check.

Roles (ADR 0003) get grants too. Acting as itself, a principal has
its own grants and those of its roles; acting as a
role (a token bound to an assignment), it has only that role's grants. Rights
held through an assignment are used, never granted onward.

Every grant has a **mode** (ADR 0003 decision 6) that applies to the ``write`` and
``risky`` actions it covers: ``free`` (allowed and audited), ``report`` (allowed,
audited and queued for the maintainer) or ``approve`` (each use waits for a person's
approval, see ``approvals``). When several grants cover an action, the strictest mode
wins. An action marked ``person_decides`` needs approval when an agent or a role does it.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from mvd.core import choices, ends, given, idle
from mvd.core.actions import (
    RETIRED,
    Action,
    ActionRegistry,
    Risk,
    UnknownActionError,
    pattern_matches,
)
from mvd.core.identity import (
    GROUPS_LEFT,
    MACHINE,
    Kind,
    Principal,
    Restriction,
    direct_roles,
    live_assignment,
)
from mvd.core.storage import Migration, Schema, Store, utc_now

# Patterns beyond exact names and "prefix.*": every action, and every read action.
SPECIAL = ("*", "*.read")
# A scope is "type:path", path segments separated by "/"; no empty, "." or ".." segment.
# Other characters are percent-encoded (upper-case hex), so any name a domain has (a
# vault folder with a space, a non-ASCII name) maps to exactly one scope.
_PCT = r"%[0-9A-F]{2}"
_SEGMENT = rf"(?:[A-Za-z0-9_]|{_PCT})(?:[A-Za-z0-9_.-]|{_PCT})*"
# Room for a 128-character name of four-byte characters, each byte as %XX, plus a prefix.
MAX_SCOPE = 2048
SCOPE = re.compile(rf"[a-z][a-z0-9_]*:{_SEGMENT}(?:/{_SEGMENT})*")

SCHEMA = Schema(
    "permissions",
    (
        Migration(
            1,
            "grants",
            (
                """CREATE TABLE grant_entry (
                    id         TEXT PRIMARY KEY,
                    principal  TEXT NOT NULL REFERENCES principal(id),
                    role       TEXT,
                    pattern    TEXT,
                    scope      TEXT,
                    granted_by TEXT NOT NULL,
                    granted_at TEXT NOT NULL,
                    CHECK ((role IS NULL) <> (pattern IS NULL))
                ) STRICT""",
                "CREATE INDEX grant_by_principal ON grant_entry (principal)",
            ),
        ),
        Migration(
            2,
            "grants to roles and groups",
            (
                """CREATE TABLE holder_grant (
                    id         TEXT PRIMARY KEY,
                    role       TEXT REFERENCES role(id),
                    grp        TEXT REFERENCES principal_group(id),
                    template   TEXT,
                    pattern    TEXT,
                    scope      TEXT,
                    granted_by TEXT NOT NULL,
                    granted_at TEXT NOT NULL,
                    CHECK ((role IS NULL) <> (grp IS NULL)),
                    CHECK ((template IS NULL) <> (pattern IS NULL))
                ) STRICT""",
                "CREATE INDEX holder_grant_by_role ON holder_grant (role)",
                "CREATE INDEX holder_grant_by_group ON holder_grant (grp)",
            ),
        ),
        Migration(
            3,
            "modes, approvals and reports",
            (
                "ALTER TABLE grant_entry ADD COLUMN mode TEXT NOT NULL DEFAULT 'free'"
                " CHECK (mode IN ('free', 'report', 'approve'))",
                "ALTER TABLE holder_grant ADD COLUMN mode TEXT NOT NULL DEFAULT 'free'"
                " CHECK (mode IN ('free', 'report', 'approve'))",
                # One approval covers one exact request (ADR 0003 decision 7).
                """CREATE TABLE approval (
                    id          TEXT PRIMARY KEY,
                    principal   TEXT NOT NULL REFERENCES principal(id),
                    assignment  TEXT REFERENCES assignment(id),
                    actor       TEXT NOT NULL,
                    action      TEXT NOT NULL,
                    scope       TEXT,
                    digest      TEXT NOT NULL,
                    summary     TEXT NOT NULL,
                    status      TEXT NOT NULL DEFAULT 'pending'
                                CHECK (status IN ('pending', 'approved', 'rejected', 'used')),
                    created_at  TEXT NOT NULL,
                    expires_at  TEXT NOT NULL,
                    decided_by  TEXT,
                    decider     TEXT REFERENCES principal(id),
                    decided_at  TEXT,
                    reason      TEXT,
                    used_at     TEXT
                ) STRICT""",
                "CREATE INDEX approval_by_status ON approval (status)",
                "CREATE INDEX approval_by_principal ON approval (principal)",
                # Actions done under mode ``report``, for the maintainer to read.
                """CREATE TABLE report_entry (
                    id      INTEGER PRIMARY KEY,
                    at      TEXT NOT NULL,
                    actor   TEXT NOT NULL,
                    action  TEXT NOT NULL,
                    target  TEXT NOT NULL,
                    seen_at TEXT
                ) STRICT""",
            ),
        ),
        Migration(
            4,
            "proposals",
            (
                # Without the right, ask someone who has it (ADR 0003 decision 15).
                """CREATE TABLE proposal (
                    id                  TEXT PRIMARY KEY,
                    principal           TEXT NOT NULL REFERENCES principal(id),
                    assignment          TEXT REFERENCES assignment(id),
                    actor               TEXT NOT NULL,
                    action              TEXT NOT NULL,
                    scope               TEXT,
                    digest              TEXT NOT NULL,
                    summary             TEXT NOT NULL,
                    reason              TEXT NOT NULL DEFAULT '',
                    status              TEXT NOT NULL DEFAULT 'pending'
                                        CHECK (status IN ('pending', 'escalated', 'approved',
                                               'rejected', 'answered', 'used')),
                    created_at          TEXT NOT NULL,
                    expires_at          TEXT NOT NULL,
                    decided_by          TEXT,
                    decider             TEXT REFERENCES principal(id),
                    decider_assignment  TEXT REFERENCES assignment(id),
                    decided_at          TEXT,
                    answer              TEXT,
                    used_at             TEXT
                ) STRICT""",
                "CREATE INDEX proposal_by_status ON proposal (status)",
                "CREATE INDEX proposal_by_principal ON proposal (principal)",
            ),
        ),
        Migration(
            5,
            "exceptions inside a grant's scope",
            (
                # A JSON list of sub-scopes the grant does not cover, or NULL.
                "ALTER TABLE grant_entry ADD COLUMN excluded TEXT",
                "ALTER TABLE holder_grant ADD COLUMN excluded TEXT",
            ),
        ),
        Migration(
            6,
            "approvals for a request on a person's instruction",
            (
                # Who carried out the person's instruction (Principal.via), or NULL.
                "ALTER TABLE approval ADD COLUMN via TEXT",
            ),
        ),
        Migration(
            7,
            "approvals reach the people who decide",
            (
                # Telling the people who may decide of an open request (by mail): when a
                # round claimed it (a lease, so a crashed round is taken over), when every
                # notice went out, and to whom one went (a JSON list of principal ids), so
                # a retry after a mail failure never mails someone twice.
                "ALTER TABLE approval ADD COLUMN notice_claimed_at TEXT",
                "ALTER TABLE approval ADD COLUMN notified_at TEXT",
                "ALTER TABLE approval ADD COLUMN notified_to TEXT",
            ),
        ),
        Migration(
            8,
            "standing orders: a person lets a role change roles and grants for them",
            (
                # One order of a person to a role (plan step 0b): the actions (space
                # separated), until ``ends_at`` or until ended by hand.
                "CREATE TABLE standing_order ("
                " id TEXT PRIMARY KEY,"
                " person TEXT NOT NULL REFERENCES principal(id),"
                " role TEXT NOT NULL REFERENCES role(id),"
                " assignment TEXT NOT NULL REFERENCES assignment(id),"
                " actions TEXT NOT NULL,"
                " created_at TEXT NOT NULL,"
                " ends_at TEXT NOT NULL,"
                " ended_at TEXT,"
                " ended_by TEXT"
                ") STRICT",
                "CREATE INDEX standing_order_role ON standing_order (role, ended_at)",
            ),
        ),
        Migration(9, "who gave a right or a role, and how", given.TABLES),
        Migration(
            10,
            "proposals reach the people who decide",
            (
                # As migration 7 did for approvals.
                "ALTER TABLE proposal ADD COLUMN notice_claimed_at TEXT",
                "ALTER TABLE proposal ADD COLUMN notified_at TEXT",
                "ALTER TABLE proposal ADD COLUMN notified_to TEXT",
                # What was already open stands on the page; no flood of mail about it.
                "UPDATE proposal SET notified_at = created_at",
            ),
        ),
        Migration(
            11,
            "single rights that count beside roles",
            (
                # 1: the right also counts for whoever signs in with a role (ADR 0028 decision 3).
                # What was given before this stays as it was (decision 22): 0, until a yes.
                "ALTER TABLE grant_entry ADD COLUMN adds_up INTEGER NOT NULL DEFAULT 1"
                " CHECK (adds_up IN (0, 1))",
                "UPDATE grant_entry SET adds_up = 0",
            ),
        ),
        Migration(
            12,
            "until when a single right lasts, and why it is there",
            (
                # NULL: it has no end. What ended gives nothing, and stays to be extended.
                "ALTER TABLE grant_entry ADD COLUMN ends_at TEXT",
                "ALTER TABLE grant_entry ADD COLUMN note TEXT NOT NULL DEFAULT ''",
            ),
        ),
        Migration(
            13,
            "packages of rights",
            (
                # What a package had when it was given (a list of actions). What MVD adds to the
                # package later is not in it until a yes (ADR 0028 decision 12).
                "ALTER TABLE grant_entry ADD COLUMN actions TEXT",
                "ALTER TABLE holder_grant ADD COLUMN actions TEXT",
            ),
        ),
        Migration(
            14,
            "no rights of a group",
            (
                # Identity migration 15 took the groups; only a role holds rights beside
                # somebody (ADR 0028 decisions 6 and 20). Nothing refers to this table.
                """CREATE TABLE holder_grant_new (
                    id         TEXT PRIMARY KEY,
                    role       TEXT NOT NULL REFERENCES role(id),
                    template   TEXT,
                    pattern    TEXT,
                    scope      TEXT,
                    granted_by TEXT NOT NULL,
                    granted_at TEXT NOT NULL,
                    mode       TEXT NOT NULL DEFAULT 'free'
                               CHECK (mode IN ('free', 'report', 'approve')),
                    excluded   TEXT,
                    actions    TEXT,
                    CHECK ((template IS NULL) <> (pattern IS NULL))
                ) STRICT""",
                "INSERT INTO holder_grant_new (id, role, template, pattern, scope, granted_by,"
                " granted_at, mode, excluded, actions) SELECT id, role, template, pattern, scope,"
                " granted_by, granted_at, mode, excluded, actions FROM holder_grant ORDER BY rowid",
                "DROP TABLE holder_grant",
                "ALTER TABLE holder_grant_new RENAME TO holder_grant",
                "CREATE INDEX holder_grant_by_role ON holder_grant (role)",
                given.HOLDER_GRANT_GONE,
            ),
            without=(("holder_grant", "grp IS NOT NULL"),),
            way_out=GROUPS_LEFT,
        ),
    ),
)

# At most this many exceptions in one grant.
MAX_EXCLUDED = 50


class Mode(StrEnum):
    FREE = "free"
    REPORT = "report"
    APPROVE = "approve"


_STRICTNESS = {Mode.FREE: 0, Mode.REPORT: 1, Mode.APPROVE: 2}


def strictest(modes: Iterable[Mode]) -> Mode:
    return max(modes, key=_STRICTNESS.__getitem__, default=Mode.FREE)


def stricter(one: Mode, other: Mode) -> bool:
    """Whether ``one`` asks more of whoever acts than ``other``."""
    return _STRICTNESS[one] > _STRICTNESS[other]


@dataclass(frozen=True)
class RoleTemplate:
    """A named bundle of action patterns. ``label`` is an i18n key."""

    name: str
    label: str
    patterns: tuple[str, ...]


@dataclass(frozen=True)
class Offer:
    """A package of rights to give (ADR 0028 decision 12): one part of MVD up to one level."""

    part: str
    level: str
    actions: tuple[str, ...]
    places: frozenset[str]  # the kinds of place it can be limited to


@dataclass(frozen=True)
class Grant:
    id: str
    principal: str
    role: str | None  # a role template, or a package (``package:tasks.work``)
    pattern: str | None
    scope: str | None
    mode: Mode = Mode.FREE
    excluded: tuple[str, ...] = ()
    ends_at: str | None = None  # None: no end
    note: str = ""
    actions: tuple[str, ...] = ()  # what the package had when it was given


@dataclass(frozen=True)
class Holder:
    """A role that holds grants: ``kind`` is ``role``."""

    kind: str
    id: str

    def __post_init__(self) -> None:
        if self.kind != "role":
            raise ValueError(f"unknown holder kind: {self.kind}")


@dataclass(frozen=True)
class HolderGrant:
    id: str
    holder: Holder
    role: str | None  # as in Grant
    pattern: str | None
    scope: str | None
    mode: Mode = Mode.FREE
    excluded: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Answer:
    """Whether a principal may do an action on a place (ADR 0028 decision 13): the mode, or None
    when it may not, and the grants that give it."""

    mode: Mode | None
    because: tuple[Grant | HolderGrant, ...] = ()


NO = Answer(None)

# Raise this with every change to how rights are counted (what :meth:`Permissions.answers` says for
# the same grants): ``mvd rights compare`` then knows that two lists were made by other rules.
COUNTING = 4


class GrantError(ValueError):
    """A grant request is not acceptable."""


class AddressError(GrantError):
    """A secret address and a risky right never go together (ADR 0028 decision 9)."""

    def __init__(self, names: Iterable[str]) -> None:
        told = ", ".join(names)
        super().__init__(f"a secret address and a risky right do not go together: {told}")


class EndError(GrantError):
    """Something that asks first or reports ends while a freer right for the same goes on."""

    def __init__(self, names: Iterable[str]) -> None:
        told = ", ".join(names)
        super().__init__(f"when this ends, a freer right for the same would be left: {told}")


CORE_ROLES = (
    RoleTemplate("viewer", "role.viewer", ("*.read",)),
    RoleTemplate("admin", "role.admin", ("*",)),
)


def _covers(pattern: str, name: str, risk: Risk) -> bool:
    if pattern == "*.read":
        return risk is Risk.READ
    if risk is Risk.RISKY:
        return pattern == name
    return pattern_matches(pattern, name)


def _is_wildcard(pattern: str) -> bool:
    return pattern in SPECIAL or pattern.endswith(".*")


def _within(inner: str, outer: str) -> bool:
    """Whether every action ``inner`` can ever cover is also covered by ``outer``."""
    if inner == outer or outer == "*":
        return True
    if outer == "*.read":
        return False  # only "*.read" itself (handled above); exact names go through allowed()
    if outer.endswith(".*"):
        prefix = outer[:-1]
        return inner.startswith(prefix) and inner != "*.read"
    return False


def _scope_covers(grant_scope: str | None, scope: str | None) -> bool:
    if grant_scope is None:
        return True
    if scope is None:
        return False
    return scope == grant_scope or scope.startswith(grant_scope + "/")


def _grant_covers(grant: Grant | HolderGrant, scope: str | None) -> bool:
    """Whether a grant reaches the object ``scope``: inside its scope and outside
    every one of its exceptions."""
    return _scope_covers(grant.scope, scope) and not any(
        _scope_covers(x, scope) for x in grant.excluded
    )


def _narrower(one: Grant | HolderGrant, other: Grant | HolderGrant) -> str | None:
    """The scope of the narrower of two grants, one of which lies inside the other."""
    return other.scope if _scope_covers(one.scope, other.scope) else one.scope


def _outer(scope: str | None, *grants: Grant | HolderGrant) -> tuple[str, ...]:
    """The exceptions of these grants inside ``scope``, without one that lies in another."""
    cut = {x for g in grants for x in g.excluded if x != scope and _scope_covers(scope, x)}
    return tuple(sorted(x for x in cut if not any(y != x and _scope_covers(y, x) for y in cut)))


def _grant_holds_within(
    grant: Grant | HolderGrant, scope: str | None, excluded: tuple[str, ...]
) -> bool:
    """Whether ``grant`` reaches every object a new grant on ``scope`` minus
    ``excluded`` could reach: the scope lies inside the grant's scope, and each of the
    grant's exceptions is outside ``scope`` or also excepted by the new grant."""
    if not _scope_covers(grant.scope, scope):
        return False
    for x in grant.excluded:
        if _scope_covers(x, scope):
            return False
        if _scope_covers(scope, x) and not any(_scope_covers(e, x) for e in excluded):
            return False
    return True


def _encode_excluded(excluded: tuple[str, ...]) -> str | None:
    return json.dumps(list(excluded)) if excluded else None


def _decode_excluded(value: object) -> tuple[str, ...]:
    return tuple(json.loads(str(value))) if value else ()


def valid_scope(scope: str) -> bool:
    return (
        len(scope) <= MAX_SCOPE
        and SCOPE.fullmatch(scope) is not None
        and ".." not in scope.split("/")
    )


def scope_segment(name: str) -> str:
    """One path segment of a scope for any non-empty name: characters outside
    ``A-Z a-z 0-9 _ . -`` and a leading ``.`` or ``-`` are percent-encoded as UTF-8."""
    if not name:
        raise ValueError("a scope segment is never empty")
    out = []
    for i, ch in enumerate(name):
        if (ch.isascii() and (ch.isalnum() or ch == "_")) or (i > 0 and ch in ".-"):
            out.append(ch)
        else:
            out.extend(f"%{b:02X}" for b in ch.encode("utf-8"))
    return "".join(out)


class Permissions:
    """Grants in one store, checked against the action registry."""

    def __init__(self, store: Store, actions: ActionRegistry) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the permissions schema")
        self._store = store
        self._actions = actions
        self._roles: dict[str, RoleTemplate] = {}
        self._scope_checks: dict[str, Callable[[str], bool]] = {}
        self._offers: dict[str, Offer] = {}
        # The places of MVD's own tools that change something; None: not known, so any may.
        self.changing_tools: Callable[[], Collection[str] | None] = lambda: None
        self.add_roles(CORE_ROLES)

    @property
    def store(self) -> Store:
        return self._store

    # -- role templates ---------------------------------------------------

    def add_roles(self, roles: Iterable[RoleTemplate]) -> None:
        for role in roles:
            if role.name in self._roles:
                raise ValueError(f"role template {role.name} is registered twice")
            self._roles[role.name] = role

    def roles(self) -> list[RoleTemplate]:
        return sorted(self._roles.values(), key=lambda r: r.name)

    # -- packages -----------------------------------------------------------

    def add_packages(self, offers: Mapping[str, Offer]) -> None:
        """What a right can be given as, by ``package:<part>.<level>``. What everybody may do is not
        in one, and a package of only that is not there."""
        for name, whole in offers.items():
            own = tuple(a for a in whole.actions if not self._actions.get(a).everyone)
            if not own:
                continue
            offer = replace(whole, actions=own)
            for action in offer.actions:
                if self._actions.get(action).risk is Risk.RISKY:
                    raise ValueError(f"{action} is risky and never comes along with {name}")
            self._offers[name] = offer

    def packages(self) -> dict[str, Offer]:
        return dict(self._offers)

    def new_in(self, grant: Grant | HolderGrant) -> list[str]:
        """What MVD added to the package since it was given: it gives nothing until a yes."""
        offer = self._offers.get(grant.role or "")
        return [a for a in offer.actions if a not in grant.actions] if offer else []

    def take_in(self, grant_id: str, actions: Iterable[str], *, by: Principal) -> bool:
        """The yes to what is new in a package: these actions count along from now on, checked as
        giving them now. False when there is no such right."""
        wanted = tuple(dict.fromkeys(actions))
        with self._store.unit() as conn:
            found = self._changeable(grant_id, by)
            if found is None:
                return False
            if not wanted or not set(wanted) <= set(self.new_in(found)):
                raise GrantError("that is not new in this package")
            until = None
            if isinstance(found, Grant):
                self._check_receiver(conn, found.principal, by)
                until = found.ends_at
                if ends.passed(until):
                    raise GrantError("this right ended: extend it first")
            self._check_holds(by, wanted, found.scope, found.mode, found.excluded, until=until)
            table = "holder_grant" if isinstance(found, HolderGrant) else "grant_entry"
            guard = self.guard(conn)
            conn.execute(
                f"UPDATE {table} SET actions = ? WHERE id = ?",  # noqa: S608 (fixed table name)
                (json.dumps([*found.actions, *wanted]), grant_id),
            )
            guard()
            given.record(conn, grant_id)
        return True

    # -- scopes a domain spells one way -------------------------------------

    def add_scope_checks(self, checks: Mapping[str, Callable[[str], bool]]) -> None:
        """For a scope type (``github``), whether a scope is in the one form its domain
        checks. Another form is refused for a grant, an exception and a narrowed token: a
        grant would never match, and an exception would silently leave nothing out."""
        for kind, check in checks.items():
            if kind in self._scope_checks:
                raise ValueError(f"scope type {kind} is checked twice")
            self._scope_checks[kind] = check

    def scope_ok(self, scope: str) -> bool:
        """A valid scope, in the form its domain checks (:meth:`add_scope_checks`)."""
        check = self._scope_checks.get(scope.split(":", 1)[0])
        return valid_scope(scope) and (check is None or check(scope))

    # -- grants -----------------------------------------------------------

    def grant(
        self,
        principal: Principal,
        *,
        by: Principal,
        role: str | None = None,
        pattern: str | None = None,
        scope: str | None = None,
        mode: Mode | str = Mode.FREE,
        bootstrap: bool = False,
        excluded: Iterable[str] = (),
        ends_at: str | None = None,
        note: str = "",
    ) -> Grant:
        """Give a principal a role template or an action pattern, optionally limited
        to ``scope``, with ``excluded`` sub-scopes it does not reach and until ``ends_at``.
        :meth:`set_end` can let it also stop after days without use."""
        until = _end(ends_at)
        note = note.strip()
        if len(note) > ends.MAX_NOTE:
            raise GrantError(f"a note has at most {ends.MAX_NOTE} characters")
        patterns = self._check_request(role, pattern, scope)
        cut = self._check_excluded(scope, excluded)
        chosen = Mode(mode)
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT removed_at FROM principal WHERE id = ?", (principal.id,)
            ).fetchone()
            if row is not None and row[0] is not None:
                raise GrantError("this agent was removed")
            if not bootstrap:
                self._check_receiver(conn, principal.id, by)
                self._check_holds(by, patterns, scope, chosen, cut, until=until)
            grant = Grant(
                "g_" + secrets.token_hex(8),
                principal.id,
                role,
                pattern,
                scope,
                chosen,
                cut,
                until,
                note,
                self._frozen(role),
            )
            guard = self.guard(conn)
            conn.execute(
                "INSERT INTO grant_entry (id, principal, role, pattern, scope, mode, granted_by,"
                " granted_at, excluded, ends_at, note, actions)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    grant.id,
                    principal.id,
                    role,
                    pattern,
                    scope,
                    chosen.value,
                    by.actor,
                    utc_now(),
                    _encode_excluded(cut),
                    until,
                    note,
                    _encode_excluded(grant.actions),
                ),
            )
            guard()
            given.record(conn, grant.id)
        return grant

    def count(self, grant_id: str, *, by: Principal) -> bool:
        """Let a single right that sleeps (from before rights added up) count along from now
        on (ADR 0028 decision 22): checked as giving it now. False when there is none."""
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT principal, role, pattern, scope, mode, excluded, adds_up, ends_at, actions"
                " FROM grant_entry WHERE id = ?",
                (grant_id,),
            ).fetchone()
            if row is None or ends.passed(row[7]):
                return False
            if row[6]:
                return True
            self._check_receiver(conn, str(row[0]), by)
            cut = _decode_excluded(row[5])
            asked = _decode_excluded(row[8]) or self._check_request(row[1], row[2], row[3])
            self._check_holds(by, asked, row[3], Mode(str(row[4])), cut, until=row[7])
            self.check_wakes(
                conn, str(row[0]), [g for g in self.grants_of(str(row[0])) if g.id == grant_id]
            )
            conn.execute("UPDATE grant_entry SET adds_up = 1 WHERE id = ?", (grant_id,))
            idle.move(conn, idle.due(conn, str(row[0]), [grant_id]))
            given.record(conn, grant_id)
        return True

    @staticmethod
    def _check_receiver(conn: sqlite3.Connection, principal_id: str, by: Principal) -> None:
        if by.id == principal_id:
            raise GrantError("nobody grants rights to themselves")
        if by.standing is not None and by.standing.agent == principal_id:
            raise GrantError("a standing order never widens its own agent")
        if by.standing is not None and _created_by(conn, principal_id) in (
            by.standing.agent,
            by.id,
        ):
            raise GrantError("a standing order never widens a principal its agent made")

    def stop_unused(self, grant: Grant, days: int) -> Grant:
        """Let a right that was given just now also stop after ``days`` without use."""
        with self._store.unit() as conn:
            self._check_stops_unused(conn, grant.principal)
            guard = self.guard(conn)
            until = idle.keep(conn, "right", grant.id, grant.principal, grant.ends_at, days)
            conn.execute("UPDATE grant_entry SET ends_at = ? WHERE id = ?", (until, grant.id))
            guard()
        return replace(grant, ends_at=until)

    def used(
        self, principal: Principal, action: str, scope: str | None = None
    ) -> Callable[[], None] | None:
        """What ``principal`` uses with an action it may do now, from everything that stops
        without use (ADR 0028 decision 27): called after the action succeeded, it moves the ends.
        None when there is nothing of that kind."""
        with self._store.reading() as conn:
            if not idle.of(conn, principal.id):
                return None
        because = self.answers(principal)(action, scope).because
        roles = {g.holder.id for g in because if isinstance(g, HolderGrant)}
        subjects = {g.id for g in because if isinstance(g, Grant)}
        with self._store.reading() as conn:
            subjects |= {a for a, role, _ in direct_roles(conn, principal.id) if role in roles}
        if principal.token is not None:
            subjects.add(principal.token)

        def moved() -> None:
            with self._store.reading() as conn:
                moves = idle.due(conn, principal.id, subjects)
            if moves:
                with self._store.quiet() as conn:
                    idle.move(conn, moves)

        return moved

    @staticmethod
    def _check_stops_unused(conn: sqlite3.Connection, who: str) -> None:
        if idle.stays(conn, who):
            raise GrantError(idle.STAYS)

    def set_end(
        self,
        grant_id: str,
        ends_at: str | None,
        *,
        by: Principal,
        unused_days: int | None = None,
    ) -> Grant | None:
        """Let a single right end at another moment, or (None) not at all: also one that ended
        already. Longer is checked as giving it now (ADR 0028 decision 29). None when there is
        no such right."""
        until = _end(ends_at)
        with self._store.unit() as conn:
            found = self._changeable(grant_id, by)
            if found is None:
                return None
            if not isinstance(found, Grant):
                raise GrantError("a right of a role has no end of its own")
            if found.principal == by.id:
                raise GrantError("nobody changes how long they have a right themselves")
            if self._from_the_start(conn, found):
                raise GrantError("the right of the first administrator has no end")
            rule = idle.of(conn, found.principal).get(grant_id)
            longer = idle.longer(found.ends_at, rule, until, unused_days)
            if unused_days is not None:
                self._check_stops_unused(conn, found.principal)
            if longer:
                self._check_receiver(conn, found.principal, by)
                asked = found.actions or self._check_request(found.role, found.pattern, found.scope)
                self._check_holds(by, asked, found.scope, found.mode, found.excluded, until=until)
            guard = self.guard(conn)
            until = idle.keep(conn, "right", grant_id, found.principal, until, unused_days)
            conn.execute("UPDATE grant_entry SET ends_at = ? WHERE id = ?", (until, grant_id))
            guard()
            given.record(conn, grant_id, changed=not longer)
        return replace(found, ends_at=until)

    @staticmethod
    def _from_the_start(conn: sqlite3.Connection, grant: Grant) -> bool:
        """The right that ``mvd init`` gave the first administrator."""
        return grant.role == "admin" and (
            conn.execute(
                "SELECT 1 FROM grant_entry g JOIN principal p ON p.id = g.principal"
                " WHERE g.id = ? AND g.granted_by = p.kind || ':' || p.name",
                (grant.id,),
            ).fetchone()
            is not None
        )

    def set_mode(self, grant_id: str, mode: Mode | str, *, by: Principal) -> bool:
        """Change the mode of a grant to a principal (``g_``) or a role (``hg_``).

        Only someone acting as themselves who holds the grant (in that mode or looser)
        changes its mode, and never on a grant of their own or a role they fill.
        An agent's change waits for a person's approval (``person_decides``).
        """
        mode = Mode(mode)
        with self._store.unit() as conn:
            found = self._changeable(grant_id, by)
            if found is None:
                return False
            if not self.holds_all(by, [replace(found, mode=mode)]):
                raise GrantError("you cannot change what you do not hold")
            table = "holder_grant" if isinstance(found, HolderGrant) else "grant_entry"
            guard = self.guard(conn)
            conn.execute(
                f"UPDATE {table} SET mode = ? WHERE id = ?",  # noqa: S608 (fixed table name)
                (mode.value, grant_id),
            )
            guard()
            # A new decision on how it works; not on whether it was given.
            given.record(conn, grant_id, changed=True)
        return True

    def revoke(self, grant_id: str, *, by: Principal | None = None) -> bool:
        """Remove a grant to a principal (``g_``) or a role (``hg_``).

        Removing a grant only takes rights away, except when the grant made an action
        stricter (``report`` or ``approve``): then removing it is checked like changing
        its mode to ``free``. ``by`` is None only for maintenance by the operator.
        """
        table = "holder_grant" if grant_id.startswith("hg_") else "grant_entry"
        with self._store.unit() as conn:
            if by is not None:
                found = self._changeable(grant_id, by)
                if found is None:
                    return False
                if found.mode is not Mode.FREE and not self.holds_all(
                    by, [replace(found, mode=Mode.FREE)]
                ):
                    raise GrantError("you cannot loosen what you do not hold freely")
            gone = conn.execute(
                f"DELETE FROM {table} WHERE id = ?",  # noqa: S608 (fixed table name)
                (grant_id,),
            ).rowcount
            idle.forget(conn)
            return gone > 0

    def drop_place(self, scope: str) -> int:
        """End every right on a place that is gone for good, or on something in it; how many."""
        gone = 0
        with self._store.unit() as conn:
            for table in ("grant_entry", "holder_grant"):
                gone += conn.execute(
                    f"DELETE FROM {table} WHERE scope = ? OR substr(scope, 1, ?) = ?",  # noqa: S608
                    (scope, len(scope) + 1, scope + "/"),
                ).rowcount
            idle.forget(conn)
        return gone

    def _changeable(self, grant_id: str, by: Principal) -> Grant | HolderGrant | None:
        """The grant, when ``by`` may change it at all; None when it does not exist."""
        if by.assignment is not None or by.restriction is not None:
            raise GrantError("only someone acting as themselves changes a grant")
        with self._store.reading() as conn:
            if grant_id.startswith("hg_"):
                row = conn.execute(
                    "SELECT role, template, pattern, scope, mode, excluded, actions"
                    " FROM holder_grant"
                    " WHERE id = ?",
                    (grant_id,),
                ).fetchone()
                if row is None:
                    return None
                holder = Holder("role", str(row[0]))
                if self.part_of(by, holder):
                    raise GrantError(f"nobody changes a {holder.kind} they are part of")
                if self.touches_stand_in(by, holder):
                    raise GrantError(f"a standing order never changes a {holder.kind} of its agent")
                return HolderGrant(
                    grant_id,
                    holder,
                    row[1],
                    row[2],
                    row[3],
                    Mode(str(row[4])),
                    _decode_excluded(row[5]),
                    _decode_excluded(row[6]),
                )
            row = conn.execute(
                "SELECT principal, role, pattern, scope, mode, excluded, ends_at, note, actions"
                " FROM grant_entry WHERE id = ?",
                (grant_id,),
            ).fetchone()
        if row is None:
            return None
        if str(row[0]) == by.id and Mode(str(row[4])) is not Mode.FREE:
            raise GrantError("nobody loosens their own grant")
        if by.standing is not None and str(row[0]) == by.standing.agent:
            raise GrantError("a standing order never changes its own agent's grants")
        if by.standing is not None and str(row[0]) == by.id:
            raise GrantError("a standing order never changes the grants of its own person")
        if by.standing is not None:
            with self._store.reading() as conn:
                maker = _created_by(conn, str(row[0]))
            if maker in (by.standing.agent, by.id):
                raise GrantError("a standing order never changes a principal its agent made")
        return Grant(
            grant_id,
            str(row[0]),
            row[1],
            row[2],
            row[3],
            Mode(str(row[4])),
            _decode_excluded(row[5]),
            row[6],
            str(row[7]),
            _decode_excluded(row[8]),
        )

    def affected(self, grant_id: str) -> str | None:
        """Whose grant this is, as a scope: ``principal:<id>`` or ``role:<id>``; None when
        there is no such grant."""
        with self._store.reading() as conn:
            if grant_id.startswith("hg_"):
                row = conn.execute(
                    "SELECT role FROM holder_grant WHERE id = ?", (grant_id,)
                ).fetchone()
                return f"role:{row[0]}" if row else None
            row = conn.execute(
                "SELECT principal FROM grant_entry WHERE id = ?", (grant_id,)
            ).fetchone()
        return f"principal:{row[0]}" if row else None

    def own_mode(self, holder: Principal, action: str, scope: str | None) -> Mode | None:
        """The strictest mode among the holder's own grants that cover ``action`` on
        ``scope``, or None when none does. Used for who may approve."""
        try:
            registered = self._actions.get(action)
        except UnknownActionError:
            return None
        modes = [
            g.mode
            for g in self.grants(holder)
            if _grant_covers(g, scope) and self.gives(g, registered)
        ]
        return strictest(modes) if modes else None

    def _check_request(
        self, role: str | None, pattern: str | None, scope: str | None
    ) -> tuple[str, ...]:
        if (role is None) == (pattern is None):
            raise GrantError("give either a role or an action pattern")
        offer = self._offers.get(role or "")
        if role is not None and offer is None and role not in self._roles:
            raise GrantError(f"unknown role template: {role}")
        if pattern is not None and pattern not in SPECIAL and not self._actions.matching(pattern):
            raise GrantError(f"pattern matches no action: {pattern}")
        if scope is not None and not self.scope_ok(scope):
            raise GrantError("invalid scope")
        named = offer.actions if offer is not None else (pattern,)
        if scope is None and any(a.given_by and a.name in named for a in self._actions):
            raise GrantError("this right names what it is for")
        if offer is not None:
            if scope is not None and scope.partition(":")[0] not in offer.places:
                raise GrantError(f"this package has nothing on {scope}")
            return offer.actions
        return self._roles[role].patterns if role is not None else (pattern or "",)

    def _frozen(self, role: str | None) -> tuple[str, ...]:
        """What a package has now, to keep with the right that gives it."""
        offer = self._offers.get(role or "")
        return offer.actions if offer else ()

    def _check_excluded(self, scope: str | None, excluded: Iterable[str]) -> tuple[str, ...]:
        """Exceptions are valid scopes strictly inside the grant's scope, without
        duplicates or one inside another; sorted, so equal sets read the same."""
        if isinstance(excluded, str):
            raise GrantError("exceptions are a list of scopes")
        cut = tuple(sorted(set(excluded)))
        if len(cut) > MAX_EXCLUDED:
            raise GrantError(f"at most {MAX_EXCLUDED} exceptions in one grant")
        for x in cut:
            if not isinstance(x, str) or not self.scope_ok(x):
                raise GrantError("invalid scope in the exceptions")
            if x == scope or not _scope_covers(scope, x):
                raise GrantError("an exception lies inside the grant's scope")
            if any(y != x and _scope_covers(y, x) for y in cut):
                raise GrantError("an exception lies inside another exception")
        return cut

    def _check_holds(
        self,
        by: Principal,
        patterns: Iterable[str],
        scope: str | None,
        mode: Mode,
        excluded: tuple[str, ...] = (),
        *,
        until: str | None = None,
    ) -> None:
        for p in patterns:
            if not self.holds(by, p, scope, excluded, until=until):
                if self.holds(by, p, scope, excluded, until=utc_now()):
                    raise GrantError(f"you cannot grant for longer than you hold it: {p}")
                raise GrantError(f"you cannot grant what you do not hold: {p}")
            if _STRICTNESS[mode] < _STRICTNESS[self._floor(by, p, scope)]:
                raise GrantError(f"you cannot grant {p} in a looser mode than you hold it")

    def _floor(self, holder: Principal, pattern: str, scope: str | None) -> Mode:
        """The strictest mode among the holder's own grants that touch any action of
        ``pattern`` on an object that overlaps ``scope``: nobody hands on a looser mode."""
        touched = {
            a.name
            for a in self._actions
            if a.risk is not Risk.READ and _covers(pattern, a.name, a.risk)
        } | {
            a.given_by
            for a in self._actions
            if a.given_by and a.risk is not Risk.READ and a.name == pattern
        }
        modes = []
        # What a role gives counts too: a stricter mode that comes with it binds the holder.
        for grant in self.effective_grants(holder):
            if not (_scope_covers(grant.scope, scope) or _scope_covers(scope, grant.scope)):
                continue
            covered = {a.name for a in self._actions if self.gives(grant, a)}
            if touched & covered:
                modes.append(grant.mode)
        return strictest(modes)

    def grant_holder(
        self,
        holder: Holder,
        *,
        by: Principal,
        role: str | None = None,
        pattern: str | None = None,
        scope: str | None = None,
        mode: Mode | str = Mode.FREE,
        excluded: Iterable[str] = (),
    ) -> HolderGrant:
        """Give a role a role template or an action pattern.

        The granter must hold it at the same or a wider scope, and may not fill
        the role: nobody widens a role they are part of.
        """
        patterns = self._check_request(role, pattern, scope)
        cut = self._check_excluded(scope, excluded)
        # The checks and the insert share one transaction, so an assignment or
        # grant change in between cannot slip past them.
        with self._store.unit() as conn:
            exists = conn.execute("SELECT 1 FROM role WHERE id = ?", (holder.id,)).fetchone()
            if exists is None:
                raise GrantError("unknown role")
            if self.part_of(by, holder):
                raise GrantError(f"nobody grants rights to a {holder.kind} they are part of")
            if self.touches_stand_in(by, holder):
                raise GrantError(f"a standing order never widens a {holder.kind} of its agent")
            chosen = Mode(mode)
            self._check_holds(by, patterns, scope, chosen, cut)
            grant = HolderGrant(
                "hg_" + secrets.token_hex(8),
                holder,
                role,
                pattern,
                scope,
                chosen,
                cut,
                self._frozen(role),
            )
            guard = self.guard(conn)
            conn.execute(
                "INSERT INTO holder_grant (id, role, template, pattern, scope, mode,"
                " granted_by, granted_at, excluded, actions)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    grant.id,
                    holder.id,
                    role,
                    pattern,
                    scope,
                    chosen.value,
                    by.actor,
                    utc_now(),
                    _encode_excluded(cut),
                    _encode_excluded(grant.actions),
                ),
            )
            guard()
            given.record(conn, grant.id)
        return grant

    def revoke_holder(self, grant_id: str) -> bool:
        with self._store.transaction() as conn:
            return conn.execute("DELETE FROM holder_grant WHERE id = ?", (grant_id,)).rowcount > 0

    def holder_grants(self, holder: Holder) -> list[HolderGrant]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, template, pattern, scope, mode, excluded, actions FROM holder_grant"
                " WHERE role = ? ORDER BY granted_at, id",
                (holder.id,),
            ).fetchall()
        return [
            HolderGrant(
                str(r[0]),
                holder,
                r[1],
                r[2],
                r[3],
                Mode(str(r[4])),
                _decode_excluded(r[5]),
                _decode_excluded(r[6]),
            )
            for r in rows
        ]

    def touches_stand_in(self, by: Principal, holder: Holder) -> bool:
        """Whether ``by`` acts under a standing order and ``holder`` is a role the acting
        agent fills: an agent never widens its own rights."""
        if by.standing is None:
            return False
        agent = Principal(by.standing.agent, "", Kind.AGENT, True)
        return self.part_of(agent, holder)

    def part_of(self, principal: Principal, holder: Holder) -> bool:
        """Whether ``principal`` fills the role.

        Filling a role means an assignment of it to the principal that has not been
        ended (also one past its end or of a disabled role): who fills a role never
        shapes it.
        """
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM assignment WHERE role = ? AND ended_at IS NULL AND principal = ?",
                (holder.id, principal.id),
            ).fetchone()
        return row is not None

    def holds_all(
        self,
        holder: Principal,
        grants: Iterable[Grant | HolderGrant],
        *,
        until: str | None = None,
    ) -> bool:
        """Whether ``holder`` holds every one of ``grants``, pattern, scope and mode alike."""
        return next(self._lacking(holder, grants, until), None) is None

    def lacking(
        self,
        holder: Principal,
        grants: Iterable[Grant | HolderGrant],
        *,
        until: str | None = None,
    ) -> list[str]:
        """The patterns in ``grants`` that ``holder`` does not hold (:meth:`holds_all`)."""
        return list(dict.fromkeys(self._lacking(holder, grants, until)))

    def _lacking(
        self, holder: Principal, grants: Iterable[Grant | HolderGrant], until: str | None
    ) -> Iterator[str]:
        """``until``: how long it is needed; a single right that ends itself sooner than that is
        needed only until then (None: without an end)."""
        for g in grants:
            own = g.ends_at if isinstance(g, Grant) else None
            need = own if ends.outlasts(until, own) else until
            for p in self._patterns(g):
                if p in RETIRED:
                    continue  # gives nothing, and never will
                if not (
                    self.holds(holder, p, g.scope, g.excluded, until=need)
                    and _STRICTNESS[g.mode] >= _STRICTNESS[self._floor(holder, p, g.scope)]
                ):
                    yield p

    def holds(
        self,
        holder: Principal,
        pattern: str,
        scope: str | None,
        excluded: tuple[str, ...] = (),
        *,
        until: str | None = None,
    ) -> bool:
        """Whether ``holder`` may hand ``pattern`` on, for objects under ``scope``
        except those under ``excluded``, until ``until`` (None: without an end): nobody gives
        for longer than they hold it (ADR 0028 decision 32). A grant of the holder with
        exceptions counts only when the new grant excepts at least as much inside ``scope``.

        An exact action name needs that action at that scope. A wildcard needs a
        wildcard of the holder that contains it, so a delegated wildcard can never
        grow past what the holder has when new actions are registered later.
        Role templates are defined in code; changing one is a reviewed change.
        """
        if not holder.active or holder.restriction is not None or holder.assignment is not None:
            # A restricted token acts, it does not delegate; neither does a role
            # (ADR 0003 decision 2: rights held through an assignment are never
            # granted onward).
            return False
        # Only the holder's own grants count: rights that come with a role are
        # used by whoever fills it, never handed on by them.
        own = [g for g in self.grants(holder) if not ends.outlasts(until, g.ends_at)]
        if not _is_wildcard(pattern):
            try:
                registered = self._actions.get(pattern)
            except UnknownActionError:
                return False
            if registered.given_by:
                # Whoever manages these things gives it, also without having it; who only has it
                # does not. A right to manage that asks first gives nothing on.
                registered = self._actions.get(registered.given_by)
                if scope is None or self._floor(holder, registered.name, scope) is Mode.APPROVE:
                    return False
            return any(
                _grant_holds_within(grant, scope, excluded) and self.gives(grant, registered)
                for grant in own
            )
        return any(
            _grant_holds_within(grant, scope, excluded)
            and any(_within(pattern, q) for q in self._patterns(grant))
            for grant in own
        )

    def covers_all(self, holder: Principal, other: Principal) -> bool:
        """Whether ``holder`` holds every grant ``other`` could act with, pattern and scope
        alike: its own and those of every role it fills now."""
        found = self.effective_grants(other)
        with self._store.reading() as conn:
            roles = direct_roles(conn, other.id)
        for role_id in dict.fromkeys(r for _, r, _ in roles):
            found.extend(self.holder_grants(Holder("role", role_id)))
        return self.holds_all(holder, found)

    def effective_grants(self, principal: Principal) -> list[Grant | HolderGrant]:
        """The grants a principal acts with right now.

        Everything it was given adds up (ADR 0028 decision 3).
        Signed in with a role: that role's grants while the assignment is live, those of every
        other role the principal fills right now (plan step 0c), and its own grants.
        Narrowed to a role (``adds`` is not set): the role's alone.
        Acting as itself: its own grants and those of its roles.
        What was given before rights added up counts only as it did then (``adds_up``).
        """
        if principal.assignment is not None:
            with self._store.reading() as conn:
                live = live_assignment(conn, principal.assignment, principal.id)
                if live is None:
                    return []
                # Only the roles named when the principal signed in (``roles``), each still
                # live: a caller can narrow a principal to its own role by leaving the rest out.
                role_ids = [live[0]] + [
                    r
                    for a, r, name in direct_roles(conn, principal.id)
                    if a != principal.assignment and name in principal.roles
                ]
            acting: list[Grant | HolderGrant] = []
            for role_id in dict.fromkeys(role_ids):
                acting.extend(self.holder_grants(Holder("role", role_id)))
            if principal.adds:
                acting.extend(self.grants_of(principal.id, adding=True))
            return acting
        found: list[Grant | HolderGrant] = list(self.grants(principal))
        with self._store.reading() as conn:
            roles = direct_roles(conn, principal.id, adding=True)
        for role in dict.fromkeys(r for _, r, _ in roles):
            found.extend(self.holder_grants(Holder("role", role)))
        return found

    def first_administrator(self) -> str | None:
        """The id of the maintainer: the active person whose ``admin`` grant it gave itself
        (only ``mvd init`` makes such a grant); None on a server without one."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT p.id FROM grant_entry g JOIN principal p ON p.id = g.principal"
                " WHERE g.role = 'admin' AND g.scope IS NULL AND p.kind = 'person'"
                " AND p.active = 1 AND g.granted_by = 'person:' || p.name"
                " ORDER BY g.granted_at LIMIT 1"
            ).fetchone()
        return str(row[0]) if row else None

    def grants(self, principal: Principal) -> list[Grant]:
        return self.grants_of(principal.id)

    def grants_of(
        self, principal_id: str, *, adding: bool = False, ended: bool = False
    ) -> list[Grant]:
        """Somebody's single rights; with ``adding`` only those that also count for whoever
        signs in with a role. ``ended``: also what ended, which gives nothing."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, principal, role, pattern, scope, mode, excluded, ends_at, note, actions"
                " FROM grant_entry WHERE principal = ? AND adds_up >= ? ORDER BY granted_at, id",
                (principal_id, int(adding)),
            ).fetchall()
        return [
            Grant(
                str(r[0]),
                str(r[1]),
                r[2],
                r[3],
                r[4],
                Mode(str(r[5])),
                _decode_excluded(r[6]),
                r[7],
                str(r[8]),
                _decode_excluded(r[9]),
            )
            for r in rows
            if ended or not ends.passed(r[7])
        ]

    def grants_mode(
        self, grants: Iterable[Grant | HolderGrant], action: str, scope: str | None
    ) -> Mode | None:
        """What these grants together give for ``action`` on ``scope``: the strictest mode of
        those that cover it (a read is always ``free``), or None. The grants only; the limit
        of a token, a standing order or an instruction comes on top (:meth:`mode`)."""
        registered = self._actions.get(action)
        modes = [g.mode for g in grants if _grant_covers(g, scope) and self.gives(g, registered)]
        if not modes:
            return None
        return Mode.FREE if registered.risk is Risk.READ else strictest(modes)

    def loosened(
        self, gone: Iterable[HolderGrant], left: Iterable[Grant | HolderGrant]
    ) -> list[Grant]:
        """What ``gone`` holds back, as the free rights it takes to give that: each action, at the
        places where a looser one of ``left`` decides without it, because the strictest mode
        wins. Another strict one in ``left`` changes nothing: it may not count on every way in."""
        rest = list(left)
        return list(
            dict.fromkeys(
                Grant("", "", None, a.name, both, Mode.FREE, _outer(both, strict, other))
                for strict in gone
                for other in rest
                if self._holds_back(strict, other)
                for both in (_narrower(strict, other),)
                for a in self._actions
                if a.risk is not Risk.READ and self.gives(strict, a) and self.gives(other, a)
            )
        )

    def _holds_back(self, strict: Grant | HolderGrant, other: Grant | HolderGrant) -> bool:
        if _STRICTNESS[strict.mode] <= _STRICTNESS[other.mode]:
            return False
        # Where both could reach: the narrower of the two, unless one makes an exception of it.
        both = _narrower(strict, other)
        if not (_grant_covers(strict, both) and _grant_covers(other, both)):
            return False
        return any(
            a.risk is not Risk.READ and self.gives(strict, a) and self.gives(other, a)
            for a in self._actions
        )

    def of_everybody(self, principal_id: str) -> list[Grant]:
        """What somebody may do without a right, as free rights that never end: only to compare
        with (:meth:`loosened`), since a right that asks first holds this back too."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT name FROM principal WHERE id = ?", (principal_id,)
            ).fetchone()
        if row is None:
            return []
        return [
            Grant(f"everybody:{a.name}", principal_id, None, a.name, None, Mode.FREE)
            for a in self._actions
            if _for_all(str(row[0]), a)
        ]

    # -- what ends and holds something back (ADR 0028 decision 32) ------------------

    def guard(self, conn: sqlite3.Connection) -> Callable[[], None]:
        """Call it before a change to what somebody has, and what it returns after it, in the same
        transaction: it raises for :meth:`address_guard`, and when a right that asks first or
        reports now ends while a freer one for the same thing goes on."""
        addresses, before = self.address_guard(conn), self._loose_ends(conn)

        def check() -> None:
            addresses()
            more = {
                pair[0]
                for pair, end in self._loose_ends(conn).items()
                if pair not in before or ends.outlasts(before[pair], end)
            }
            if more:
                raise EndError(_names(conn, more))

        return check

    def _loose_ends(self, conn: sqlite3.Connection) -> dict[tuple[str, str, str], str]:
        """``(who, strict right, freer right)``, with the end of the strict one, wherever the
        freer one outlasts it.
        Also what does not count now, such as of a role that is off."""
        now = utc_now()
        some = conn.execute(
            "SELECT principal FROM grant_entry WHERE ends_at > :now AND mode <> 'free'"
            " UNION SELECT a.principal FROM assignment a WHERE a.ended_at IS NULL"
            "  AND a.ends_at > :now AND EXISTS"
            "  (SELECT 1 FROM holder_grant h WHERE h.role = a.role AND h.mode <> 'free')",
            {"now": now},
        ).fetchall()
        found: dict[tuple[str, str, str], str] = {}
        for (who,) in some:
            has = self._with_ends(conn, str(who))
            most = self._with_ends(conn, str(who), most=True)
            talks = [(g, None) for g in self.of_everybody(str(who))]
            for strict, end in has.values():
                if end is None or strict.mode is Mode.FREE:
                    continue
                found |= {
                    (str(who), strict.id, other.id): end
                    for other, last in (*most.values(), *talks)
                    if ends.outlasts(last, end) and self._holds_back(strict, other)
                }
        return found

    def _with_ends(
        self, conn: sqlite3.Connection, who: str, *, most: bool = False
    ) -> dict[str, tuple[Grant | HolderGrant, str | None]]:
        """Everything somebody has, each with the last moment it is there when nobody uses it;
        with ``most``, when it is used all the time."""
        rules = idle.of(conn, who) if most else {}

        def last(subject: str, end: str | None) -> str | None:
            return rules[subject].last if subject in rules else end

        found: dict[str, tuple[Grant | HolderGrant, str | None]] = {
            g.id: (g, last(g.id, g.ends_at)) for g in self.grants_of(who)
        }
        rows = conn.execute(
            "SELECT role, ends_at, id FROM assignment WHERE ended_at IS NULL AND principal = ?",
            (who,),
        ).fetchall()
        for role, end, given_by in rows:
            if ends.passed(end):
                continue
            end = last(str(given_by), end)
            for g in self.holder_grants(Holder("role", str(role))):
                known = found.get(g.id)
                if known is None or ends.outlasts(end, known[1]):
                    found[g.id] = (g, end)
        return found

    def within_limit(self, limit: Restriction, action: str, scope: str | None) -> bool:
        """Whether the limit of a token leaves ``action`` on ``scope`` open."""
        registered = self._actions.get(action)
        return any(_covers(p, registered.name, registered.risk) for p in limit.patterns) and any(
            _scope_covers(s, scope) for s in (limit.scope, *limit.also)
        )

    def reaches_limit(self, grant: Grant | HolderGrant, limit: Restriction) -> bool:
        """Whether a token with this limit can use anything of the grant."""
        return any(
            _grant_covers(grant, s) or (_scope_covers(s, grant.scope) and s != grant.scope)
            for s in (limit.scope, *limit.also)
        ) and any(
            self.gives(grant, a) and any(_covers(p, a.name, a.risk) for p in limit.patterns)
            for a in self._actions
        )

    # -- the check --------------------------------------------------------

    def allowed(self, principal: Principal, action: str, scope: str | None = None) -> bool:
        """Whether ``principal`` may do ``action`` on the object ``scope`` (in any mode)."""
        return self.mode(principal, action, scope) is not None

    def mode(self, principal: Principal, action: str, scope: str | None = None) -> Mode | None:
        """How ``principal`` may do ``action`` on ``scope``, or None when it may not
        (:meth:`answer`)."""
        return self.answer(principal, action, scope).mode

    def answer(self, principal: Principal, action: str, scope: str | None = None) -> Answer:
        """The one answer to "may this one do that, there": the strictest mode of the grants
        that cover it, and those grants. Reads are always ``free``. For a principal ``within``
        another one both must have it, the stricter mode counts, and the grants are its own."""
        return self.answers(principal)(action, scope)

    def answers(
        self, principal: Principal, *, held: Sequence[Grant | HolderGrant] | None = None
    ) -> Callable[[str, str | None], Answer]:
        """:meth:`answer` for one principal and many questions at one moment: its grants are
        looked up once, at the first question that needs them. With ``held``, what it could do
        with those grants instead of its own; that is for showing, never for a check."""
        if principal.within is not None:
            own = self.answers(replace(principal, within=None), held=held)
            other = self.answers(principal.within)

            def both(action: str, scope: str | None) -> Answer:
                mine, theirs = own(action, scope), other(action, scope)
                if mine.mode is None or theirs.mode is None:
                    return NO
                return Answer(strictest([mine.mode, theirs.mode]), mine.because)

            return both

        aside: list[Grant | HolderGrant] | None = None

        def covering(
            grants: Iterable[Grant | HolderGrant], action: Action, scope: str | None
        ) -> tuple[Grant | HolderGrant, ...]:
            return tuple(g for g in grants if _grant_covers(g, scope) and self.gives(g, action))

        def one(action: str, scope: str | None) -> Answer:
            nonlocal held, aside
            if not principal.active:
                return NO
            try:
                registered = self._actions.get(action)
            except UnknownActionError:
                return NO
            limit = principal.restriction
            if limit is not None and not self.within_limit(limit, action, scope):
                return NO
            if principal.chosen is not None and not choices.admits(
                principal.chosen, registered.name, scope, changing=self._changing(registered)
            ):
                return NO
            if held is None:
                held = self.effective_grants(principal)
            because = covering(held, registered, scope)
            mode = _mode(
                principal, registered, because, everyone=_for_all(principal.name, registered)
            )
            if mode is None:
                return NO
            if registered.risk is not Risk.READ and mode is not Mode.APPROVE:
                if aside is None:
                    aside = self._set_aside(principal)
                mode = strictest([mode, *(g.mode for g in covering(aside, registered, scope))])
            return Answer(mode, because)

        return one

    def _set_aside(self, principal: Principal) -> list[Grant | HolderGrant]:
        """What the roles give that somebody also fills but does not act in here. It adds nothing,
        but its stricter mode counts: with the single rights along (``adds``), acting in one role
        would otherwise be freer than the key of the same agent."""
        if principal.assignment is None or not principal.adds:
            return []
        with self._store.reading() as conn:
            others = [
                role
                for _, role, name in direct_roles(conn, principal.id)
                if name not in principal.roles and name != principal.role
            ]
        return [g for role in others for g in self.holder_grants(Holder("role", role))]

    def holder_allowed(self, holder: Holder, action: str, scope: str | None = None) -> bool:
        """Whether an active role holds ``action`` on ``scope``: what whoever acts as it may do,
        also while nobody does."""
        try:
            registered = self._actions.get(action)
        except UnknownActionError:
            return False
        with self._store.reading() as conn:
            row = conn.execute("SELECT active FROM role WHERE id = ?", (holder.id,)).fetchone()
        if row is None or not row[0]:
            return False
        return any(
            _grant_covers(grant, scope) and self.gives(grant, registered)
            for grant in self.holder_grants(holder)
        )

    # -- secret addresses (ADR 0028 decision 9) ----------------------------------

    def risky(self, grant: Grant | HolderGrant) -> bool:
        """Whether a grant is for a risky action, at whatever place."""
        return any(a.risk is Risk.RISKY and self.gives(grant, a) for a in self._actions)

    def _risky_grants(self, conn: sqlite3.Connection, principal_id: str) -> set[str]:
        """The ids of every risky grant somebody has, by itself or through a role. One that
        does not count now, such as of a role that is off, is there too."""
        rows = conn.execute(
            "SELECT DISTINCT role FROM assignment WHERE ended_at IS NULL"
            " AND (ends_at IS NULL OR ends_at > ?) AND principal = ?",
            (utc_now(), principal_id),
        ).fetchall()
        found: list[Grant | HolderGrant] = [*self.grants_of(principal_id)]
        for (role,) in rows:
            found += self.holder_grants(Holder("role", str(role)))
        return {g.id for g in found if self.risky(g)}

    def check_address(self, principal_id: str) -> None:
        """Raise when this agent cannot have a (new) secret address."""
        with self._store.reading() as conn:
            if self._risky_grants(conn, principal_id):
                raise AddressError(_names(conn, [principal_id]))

    def check_wakes(
        self, conn: sqlite3.Connection, principal_id: str, grants: Iterable[Grant | HolderGrant]
    ) -> None:
        """Raise when what slept until now is risky and its agent has a secret address.
        :meth:`address_guard` does not see it: what sleeps is there for it already."""
        if (principal_id in _addressed(conn)) and any(self.risky(g) for g in grants):
            raise AddressError(_names(conn, [principal_id]))

    def address_guard(self, conn: sqlite3.Connection) -> Callable[[], None]:
        """Call it before a change that gives somebody something, and what it returns after it, in
        the same transaction: that raises when anybody with a secret address has a risky right
        more. What such an agent had already keeps working, also after its
        role was off for a while."""

        def now() -> set[tuple[str, str]]:
            return {(who, g) for who in _addressed(conn) for g in self._risky_grants(conn, who)}

        before = now()

        def check() -> None:
            if more := now() - before:
                raise AddressError(_names(conn, {who for who, _ in more}))

        return check

    def gives(self, grant: Grant | HolderGrant, action: Action) -> bool:
        """Whether a grant is for this action, at whatever place. An action that is given one
        thing at a time (``Action.given_by``) takes a right that names both it and the thing."""
        if action.given_by:
            named = grant.actions if grant.pattern is None else (grant.pattern,)
            return grant.scope is not None and action.name in named
        return any(_covers(p, action.name, action.risk) for p in self._patterns(grant))

    def _changing(self, action: Action) -> Collection[str] | None:
        """For :func:`mvd.core.choices.admits`."""
        return None if action.risk is Risk.READ else self.changing_tools()

    def actions_of(self, grant: Grant | HolderGrant) -> list[str]:
        """Every registered action that this right gives, somewhere."""
        return [a.name for a in self._actions if self.gives(grant, a)]

    def patterns(self, grant: Grant | HolderGrant) -> tuple[str, ...]:
        """The action patterns a grant gives, its template written out."""
        return self._patterns(grant)

    def _patterns(self, grant: Grant | HolderGrant) -> tuple[str, ...]:
        if grant.pattern is not None:
            return (grant.pattern,)
        if grant.actions:
            return grant.actions
        template = self._roles.get(grant.role or "")
        return template.patterns if template else ()

    def allowed_actions(self, principal: Principal, *, given: bool = False) -> list[str]:
        """Every action name the principal may do on some object; ``given``: only by a right, not
        what everybody may do."""
        if principal.within is not None:
            other = set(self.allowed_actions(principal.within, given=given))
            own = self.allowed_actions(replace(principal, within=None), given=given)
            return [a for a in own if a in other]
        if not principal.active:
            return []
        grants = self.effective_grants(principal)
        limit = principal.restriction
        return [
            a.name
            for a in self._actions
            if (
                (not given and _for_all(principal.name, a)) or any(self.gives(g, a) for g in grants)
            )
            and (limit is None or any(_covers(p, a.name, a.risk) for p in limit.patterns))
            and (
                principal.chosen is None
                or choices.names(principal.chosen, a.name, changing=self._changing(a))
            )
        ]


def by_itself(because: Iterable[Grant | HolderGrant]) -> bool:
    """Whether at least one of these grants is not through a role: what came through a role is
    not decided with or handed on (ADR 0028 decision 5)."""
    return any(isinstance(g, Grant) for g in because)


def _for_all(name: str, registered: Action) -> bool:
    """Whether who has this name may do it without any right (ADR 0028 decision 14)."""
    return registered.everyone and not name.startswith(MACHINE)


def _mode(
    principal: Principal,
    registered: Action,
    because: tuple[Grant | HolderGrant, ...],
    *,
    everyone: bool = False,
) -> Mode | None:
    """The mode in which ``principal`` may do an action that these grants cover, or that
    ``everyone`` may do."""
    if not because and not everyone:
        return None
    found = strictest(g.mode for g in because) if because else Mode.FREE
    if principal.standing is not None:
        # A standing order: only its actions (and the reads it needs), each change
        # reported afterwards; the order is the person's decision, so it never waits
        # for an approval.
        if registered.name not in principal.standing.actions:
            return None
        if registered.risk is Risk.READ:
            return Mode.FREE
        if found is Mode.APPROVE or registered.name in principal.asks:
            # What the person may only do after an approval is outside any order.
            return None
        if registered.person_decides and not by_itself(because):
            return None  # the person has it through a role, and needs an approval as well
        return strictest([found, Mode.REPORT])
    if registered.risk is Risk.READ:
        return Mode.FREE
    if registered.name in principal.asks:
        return Mode.APPROVE
    if registered.person_decides and (
        principal.kind is not Kind.PERSON
        or principal.assignment is not None
        or not by_itself(because)
    ):
        return Mode.APPROVE
    if principal.via is not None and (registered.risk is Risk.RISKY or registered.person_decides):
        # On a person's instruction, a risky change still waits for that person.
        return Mode.APPROVE
    return found


def _end(moment: str | None) -> str | None:
    try:
        return ends.stored(datetime.fromisoformat(moment) if moment is not None else None)
    except ValueError as exc:
        raise GrantError(str(exc)) from None


def _addressed(conn: sqlite3.Connection) -> set[str]:
    """Who has a secret address that works."""
    rows = conn.execute(
        "SELECT DISTINCT principal FROM token WHERE via = 'url' AND revoked_at IS NULL"
        " AND (expires_at IS NULL OR expires_at > ?)"
        # The address of a role that was ended for good never works again.
        " AND NOT EXISTS (SELECT 1 FROM assignment a WHERE a.id = token.assignment"
        " AND a.ended_at IS NOT NULL)",
        (utc_now(),),
    ).fetchall()
    return {str(r[0]) for r in rows}


def _names(conn: sqlite3.Connection, ids: Iterable[str]) -> list[str]:
    found = (conn.execute("SELECT name FROM principal WHERE id = ?", (i,)).fetchone() for i in ids)
    return sorted(str(row[0]) for row in found if row is not None)


def _created_by(conn: sqlite3.Connection, principal_id: str) -> str | None:
    row = conn.execute("SELECT created_by FROM principal WHERE id = ?", (principal_id,)).fetchone()
    return str(row[0]) if row and row[0] is not None else None
