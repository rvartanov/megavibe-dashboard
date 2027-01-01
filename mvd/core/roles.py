"""Roles, groups and assignments (ADR 0003).

- A **role** is a named job in the estate. It holds grants (``Permissions.grant_holder``)
  but has no credentials and never signs in.
- A **group** is a set of principals; an **umbrella group** is a set of groups and is
  never itself a member, so nesting stays one level deep. Groups hold grants too.
- An **assignment** links one principal or one group to one role, optionally until a
  stated time, always with all of the role's grants. A token bound to an assignment
  acts as that role only (``Identities.issue_token(assignment=...)``).

Assigning a role or adding a member counts as granting the role's or group's rights:
the one who does it must hold every one of those grants as their own (rights that come
through a group or an assignment never count), may not be the assignee or part of the
group, and never gives one to a principal they created. Every check runs in the same
transaction as the change it guards. Delegation rules (ADR 0003 decision 16) that lift
parts of this come later.

These methods check authority between principals; the web and MCP layers still run
them through ``Core.perform`` with ``core.role.manage``, which is ``risky``.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime

from mvd.core import ends, given, idle
from mvd.core.identity import (
    NAME,
    Identities,
    IdentityError,
    Kind,
    NameTakenError,
    Principal,
    Sort,
    clean_display_name,
    direct_roles,
    live_assignment,
    principal_groups,
    same_name,
)
from mvd.core.permissions import Grant, Holder, HolderGrant, Mode, Permissions
from mvd.core.storage import Store, utc_now

DESCRIPTION_LENGTH = 500
BRIEFING_LENGTH = 8000


class RoleError(ValueError):
    """A role, group or assignment request is not acceptable. With a ``code`` the pages say it
    in the reader's language, filled in with ``about``."""

    def __init__(
        self, text: str, code: str = "", about: Mapping[str, str | list[str]] | None = None
    ) -> None:
        super().__init__(text)
        self.code = code
        self.about = dict(about or {})


@dataclass(frozen=True)
class Role:
    id: str
    name: str
    description: str
    active: bool
    # A second name the role answers to, such as that of the agent that fills it.
    alias: str | None = None
    # What people read instead of the name (decision 20); nothing finds the role by it.
    display_name: str | None = None
    # How to work in this role, for whoever fills it: where things are, what to leave alone.
    # It informs and never grants; the role's rights are its grants.
    briefing: str = ""

    @property
    def holder(self) -> Holder:
        return Holder("role", self.id)


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    umbrella: bool

    @property
    def holder(self) -> Holder:
        return Holder("group", self.id)


@dataclass(frozen=True)
class Assignment:
    id: str
    role: str
    principal: str | None
    group: str | None
    ends_at: str | None
    ended_at: str | None


def _sleeps(conn: sqlite3.Connection, assignment_id: str, who: Principal) -> bool:
    """Whether a role somebody had before rights added up (ADR 0028 decision 22) does nothing:
    it only counts for a way in that was made for a role, and they have others."""
    adding, in_a_role, others = conn.execute(
        "SELECT (SELECT adds_up FROM assignment WHERE id = ?1),"
        " EXISTS (SELECT 1 FROM token WHERE principal = ?2 AND revoked_at IS NULL"
        " AND assignment IS NOT NULL)"
        " OR EXISTS (SELECT 1 FROM oauth_grant WHERE principal = ?2 AND revoked_at IS NULL"
        " AND assignment <> ''),"
        " EXISTS (SELECT 1 FROM token WHERE principal = ?2 AND revoked_at IS NULL)"
        " OR EXISTS (SELECT 1 FROM oauth_grant WHERE principal = ?2 AND revoked_at IS NULL)",
        (assignment_id, who.id),
    ).fetchone()
    # An agent without any way in may still work inside MVD, in its role.
    return not adding and not in_a_role and (bool(others) or who.kind is Kind.PERSON)


def _role(row: sqlite3.Row | tuple[object, ...]) -> Role:
    alias, shown = (None if value is None else str(value) for value in (row[4], row[5]))
    return Role(str(row[0]), str(row[1]), str(row[2]), bool(row[3]), alias, shown, str(row[6]))


def _group(row: sqlite3.Row | tuple[object, ...]) -> Group:
    return Group(str(row[0]), str(row[1]), str(row[2]) == "umbrella")


def _end(moment: datetime | None) -> str | None:
    try:
        return ends.stored(moment)
    except ValueError as exc:
        raise RoleError(str(exc)) from None


def _assignment(row: sqlite3.Row | tuple[object, ...]) -> Assignment:
    def text(value: object) -> str | None:
        return None if value is None else str(value)

    return Assignment(
        str(row[0]), str(row[1]), text(row[2]), text(row[3]), text(row[4]), text(row[5])
    )


_ROLE_COLUMNS = "id, name, description, active, alias, display_name, briefing"
# MVD finds this role by its name (``mvd.core.proposals``), so that name stays put.
FIXED = "concierge"
_ASSIGNMENT_COLUMNS = "id, role, principal, grp, ends_at, ended_at"


class Roles:
    """Roles, groups and assignments in one store."""

    def __init__(self, store: Store, identities: Identities, permissions: Permissions) -> None:
        self._store = store
        self._identities = identities
        self._permissions = permissions

    # -- roles ------------------------------------------------------------

    def create_role(self, name: str, *, by: Principal, description: str = "") -> Role:
        _check_role_name(name)
        if len(description) > DESCRIPTION_LENGTH:
            raise RoleError("the description is too long")
        role = Role("r_" + secrets.token_hex(8), name, description, True)
        try:
            with self._store.unit() as conn:
                self._check_free(conn, name)
                self._check_nobody(name)
                conn.execute(
                    "INSERT INTO role (id, name, description, created_by, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (role.id, name, description, by.actor, utc_now()),
                )
        except sqlite3.IntegrityError:
            raise _name_used("role name already in use", name) from None
        return role

    def role(self, role_id: str) -> Role | None:
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {_ROLE_COLUMNS} FROM role WHERE id = ?",  # noqa: S608 (fixed columns)
                (role_id,),
            ).fetchone()
        return _role(row) if row else None

    def role_by_name(self, name: str) -> Role | None:
        """The role with this name or this alias; no two roles share one."""
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {_ROLE_COLUMNS} FROM role WHERE name = ? OR alias = ?",  # noqa: S608
                (name, name),
            ).fetchone()
        return _role(row) if row else None

    def roles(self) -> list[Role]:
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_ROLE_COLUMNS} FROM role ORDER BY name"  # noqa: S608 (fixed columns)
            ).fetchall()
        return [_role(r) for r in rows]

    @staticmethod
    def _check_free(conn: sqlite3.Connection, name: str, but: str = "") -> None:
        if conn.execute(
            "SELECT 1 FROM role WHERE id <> ? AND (name = ? OR alias = ?)", (but, name, name)
        ).fetchone():
            raise _name_used("role name already in use", name)
        shown = conn.execute(
            "SELECT display_name FROM role WHERE id <> ? AND display_name IS NOT NULL", (but,)
        ).fetchall()
        if any(same_name(name, str(row[0])) for row in shown):
            raise _name_used("role name already in use", name)
        if conn.execute(
            "SELECT 1 FROM role_past_name WHERE role <> ? AND name = ?", (but, name)
        ).fetchone():
            raise RoleError(
                f"another role was called {name!r}: a machine or service may mean it",
                "name_used",
                {"name": name},
            )

    def _check_nobody(self, name: str) -> None:
        """A new name of a role is nobody's name (ADR 0028 decision 2), also not of who was
        removed: the log still names them. What is double already keeps working."""
        everybody = [p.name for p in self._identities.all(removed=True)]
        everybody += self._identities.display_names().values()
        if any(same_name(name, other) for other in everybody):
            raise _name_used("role name already in use", name)

    def free_name(self, wanted: str) -> str:
        """``wanted``, or the first of ``wanted-2``, ``wanted-3``... that a new connection can
        have: as an entity and as a role of its own. Only a suggestion; nothing is kept."""
        for name in (wanted, *(f"{wanted}-{n}" for n in range(2, 100))):
            try:
                self._identities.check_free(name)
                with self._store.reading() as conn:
                    self._check_free(conn, name)
            except (IdentityError, RoleError):
                continue
            return name
        return wanted

    def role_once_named(self, name: str) -> Role | None:
        """The role that had this name before it was renamed."""
        with self._store.reading() as conn:
            row = conn.execute("SELECT role FROM role_past_name WHERE name = ?", (name,)).fetchone()
        return self.role(str(row[0])) if row else None

    def describe_role(
        self, role_id: str, *, by: Principal, name: str, alias: str | None, description: str
    ) -> Role:
        """Change what a role is called and what it says about itself; its rights, whoever
        fills it and their keys stay. With the old name as the alias, everything that names
        the role keeps finding it; without it, no other role ever gets that name.

        A machine's own policy names a role (ADR 0016), so like its rights this is not for
        whoever fills the role."""
        self._check_authority(by)
        _check_role_name(name)
        if alias is not None:
            _check_role_name(alias)
            if alias == name:
                raise RoleError("the alias is another name than the role's own")
        if len(description) > DESCRIPTION_LENGTH:
            raise RoleError("the description is too long")
        with self._store.unit() as conn:
            role = self.role(role_id)
            if role is None:
                raise RoleError("unknown role")
            if self._permissions.part_of(by, role.holder) or self._permissions.touches_stand_in(
                by, role.holder
            ):
                raise RoleError("nobody renames a role they fill")
            if name != role.name:
                if FIXED in (name, role.name):
                    raise RoleError(f"the name {FIXED} belongs to one role and stays")
                self._check_unscoped(conn, role.name)
                self._check_unscoped(conn, name)
            if alias == FIXED:
                raise RoleError(f"the name {FIXED} belongs to one role and stays")
            for wanted in filter(None, (name, alias)):
                self._check_free(conn, wanted, role.id)
                # What this role is or was called stays its own, also when it is double.
                once = conn.execute(
                    "SELECT 1 FROM role_past_name WHERE role = ? AND name = ?", (role.id, wanted)
                ).fetchone()
                if wanted not in (role.name, role.alias) and once is None:
                    self._check_nobody(wanted)
            if name != role.name:
                conn.execute(
                    "INSERT OR IGNORE INTO role_past_name (name, role) VALUES (?, ?)",
                    (role.name, role.id),
                )
            conn.execute(
                "UPDATE role SET name = ?, alias = ?, description = ? WHERE id = ?",
                (name, alias, description, role.id),
            )
        return replace(role, name=name, description=description, alias=alias)

    def set_display_name(self, role_id: str, text: str | None, *, by: Principal) -> Role:
        """What people read instead of the role's name; None or empty: the name itself. It is
        never what another role or anybody is called, and like the name not for whoever fills
        the role."""
        self._check_authority(by)
        try:
            shown = clean_display_name(text)
        except IdentityError as exc:
            raise RoleError(str(exc)) from None
        with self._store.unit() as conn:
            role = self.role(role_id)
            if role is None:
                raise RoleError("unknown role")
            if self._permissions.part_of(by, role.holder) or self._permissions.touches_stand_in(
                by, role.holder
            ):
                raise RoleError("nobody renames a role they fill")
            others = [r for r in self.roles() if r.id != role.id]
            taken = [n for r in others for n in (r.name, r.alias, r.display_name) if n]
            taken += [p.name for p in self._identities.all() if p.kind is Kind.PERSON]
            if shown and any(same_name(shown, n) for n in taken):
                raise _name_used("role name already in use", shown)
            if shown and shown != role.display_name:
                self._check_nobody(shown)
            conn.execute("UPDATE role SET display_name = ? WHERE id = ?", (shown, role.id))
        return replace(role, display_name=shown)

    def brief_role(self, role_id: str, *, by: Principal, briefing: str) -> Role:
        """Write what the role is told about how to work. Whoever may writes it (the route
        checks the right), a person or an agent, also for a role they fill: it is part of
        setting MVD up, it grants nothing, and the log says who wrote which text."""
        if not by.active:
            raise RoleError("not active")
        if by.restriction is not None:
            raise RoleError("a narrowed key does not write what a role is told")
        if by.standing is not None:
            # A standing order covers that order only; it does not tell roles how to work.
            raise RoleError("a standing order does not write what a role is told")
        briefing = briefing.strip()
        if len(briefing) > BRIEFING_LENGTH:
            raise RoleError("the briefing is too long")
        with self._store.unit() as conn:
            row = conn.execute(
                f"SELECT {_ROLE_COLUMNS} FROM role WHERE id = ?",  # noqa: S608 (fixed columns)
                (role_id,),
            ).fetchone()
            if row is None:
                raise RoleError("unknown role")
            role = _role(row)
            if role.name == FIXED:
                # The Concierge inside MVD is told how to work by MVD itself.
                raise RoleError(f"the role {FIXED} has no briefing")
            conn.execute("UPDATE role SET briefing = ? WHERE id = ?", (briefing, role.id))
        return replace(role, briefing=briefing)

    @staticmethod
    def _check_unscoped(conn: sqlite3.Connection, name: str) -> None:
        """A right or a key limited to ``role:<name>`` (agent tokens for that role) would
        point at nothing, and later at whoever gets the name: end it first."""
        scope = f"role:{name}"
        inside = f'%"{scope}"%'
        for table, extra in (
            ("grant_entry", "excluded"),
            ("holder_grant", "excluded"),
            ("token", "also"),
        ):
            live = " AND revoked_at IS NULL" if table == "token" else ""
            if conn.execute(
                f"SELECT 1 FROM {table} WHERE (scope = ? OR {extra} LIKE ?){live}",  # noqa: S608 (fixed names)
                (scope, inside),
            ).fetchone():
                raise RoleError(f"a right or a key is limited to {scope}: end that first")

    def set_role_active(self, role_id: str, active: bool, *, by: Principal) -> None:
        """Disabling a role stops every entity acting as it, at the next request.

        Enabling it gives its grants back to every assignee, so that is checked like
        handing the role out: ``by`` holds all its grants and does not fill it.
        """
        self._check_authority(by)
        with self._store.unit() as conn:
            role = self.role(role_id)
            if role is None:
                raise RoleError("unknown role")
            if active and not role.active:
                if self._permissions.part_of(by, role.holder):
                    raise RoleError("nobody hands out a role they fill")
                if self._permissions.touches_stand_in(by, role.holder):
                    raise RoleError("a standing order never enables a role its agent fills")
                self._check_holder(by, role.holder)
            if role.active and not active:
                for one in self.assignments(role.id):
                    self._check_loosens(conn, by, one, role)
            conn.execute("UPDATE role SET active = ? WHERE id = ?", (int(active), role_id))

    # -- groups -----------------------------------------------------------

    def create_group(self, name: str, *, by: Principal, umbrella: bool = False) -> Group:
        _check_name(name)
        group = Group("grp_" + secrets.token_hex(8), name, umbrella)
        try:
            with self._store.transaction() as conn:
                conn.execute(
                    "INSERT INTO principal_group (id, name, kind, created_by, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (group.id, name, "umbrella" if umbrella else "group", by.actor, utc_now()),
                )
        except sqlite3.IntegrityError:
            raise _name_used("group name already in use", name) from None
        return group

    def group(self, group_id: str) -> Group | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, name, kind FROM principal_group WHERE id = ?", (group_id,)
            ).fetchone()
        return _group(row) if row else None

    def groups(self) -> list[Group]:
        with self._store.reading() as conn:
            rows = conn.execute("SELECT id, name, kind FROM principal_group ORDER BY name")
            return [_group(r) for r in rows]

    def groups_of(self, principal: Principal) -> list[Group]:
        """The groups a principal is in, with the umbrella groups over them."""
        with self._store.reading() as conn:
            ids = principal_groups(conn, principal.id)
        return [g for g in (self.group(i) for i in ids) if g is not None]

    def members(self, group_id: str) -> list[str]:
        """Principal ids of a group, or group ids of an umbrella group."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT principal FROM group_member WHERE grp = ?"
                " UNION SELECT grp FROM umbrella_member WHERE umbrella = ? ORDER BY 1",
                (group_id, group_id),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def add_member(self, group_id: str, member: Principal, *, by: Principal) -> None:
        """Add a principal to a group: a grant of the group's rights to the member."""
        try:
            with self._store.unit() as conn:
                group = self._existing_group(group_id)
                if group.umbrella:
                    raise RoleError("an umbrella group holds groups, not principals")
                self._check_giver(by, member)
                umbrellas = self._umbrellas_over(group.id)
                if {group.id, *umbrellas} & set(self._groups_of(by)):
                    raise RoleError("nobody widens a group they are in")
                self._check_covers(by, [group.id, *umbrellas])
                guard = self._permissions.guard(conn)
                conn.execute(
                    "INSERT INTO group_member (grp, principal, added_by, added_at)"
                    " VALUES (?, ?, ?, ?)",
                    (group.id, member.id, by.actor, utc_now()),
                )
                guard()
        except sqlite3.IntegrityError:
            raise RoleError("already a member, or unknown principal") from None

    def remove_member(self, group_id: str, member_id: str, *, by: Principal) -> bool:
        self._check_authority(by)
        if by.standing is not None:
            # Taking someone out of a group can loosen what they may do (an approve-mode
            # grant of the group): never under a standing order.
            raise RoleError("a standing order never takes members out of a group")
        with self._store.transaction() as conn:
            return (
                conn.execute(
                    "DELETE FROM group_member WHERE grp = ? AND principal = ?",
                    (group_id, member_id),
                ).rowcount
                > 0
            )

    def add_to_umbrella(self, umbrella_id: str, group_id: str, *, by: Principal) -> None:
        """Put a group under an umbrella group: a grant of the umbrella's rights to it."""
        self._check_authority(by)
        try:
            with self._store.unit() as conn:
                umbrella = self._existing_group(umbrella_id)
                group = self._existing_group(group_id)
                if not umbrella.umbrella or group.umbrella:
                    raise RoleError("an umbrella group holds plain groups only")
                if group.id in self._groups_of(by) or umbrella.id in self._groups_of(by):
                    raise RoleError("nobody widens a group they are in")
                # Every member of the group gets the umbrella's rights and roles.
                for member_id in self.members(group.id):
                    found = self._identities.get(member_id)
                    if found is not None:
                        self._check_giver(by, found)
                self._check_covers(by, [umbrella.id])
                guard = self._permissions.guard(conn)
                conn.execute(
                    "INSERT INTO umbrella_member (umbrella, grp, added_by, added_at)"
                    " VALUES (?, ?, ?, ?)",
                    (umbrella.id, group.id, by.actor, utc_now()),
                )
                guard()
        except sqlite3.IntegrityError:
            raise RoleError("the group is already under this umbrella") from None

    def remove_from_umbrella(self, umbrella_id: str, group_id: str, *, by: Principal) -> bool:
        self._check_authority(by)
        if by.standing is not None:
            raise RoleError("a standing order never takes groups out of an umbrella")
        with self._store.transaction() as conn:
            return (
                conn.execute(
                    "DELETE FROM umbrella_member WHERE umbrella = ? AND grp = ?",
                    (umbrella_id, group_id),
                ).rowcount
                > 0
            )

    # -- assignments ------------------------------------------------------

    def assign(
        self,
        role_id: str,
        *,
        by: Principal,
        principal: Principal | None = None,
        group_id: str | None = None,
        ends_at: datetime | None = None,
        unused_days: int | None = None,
    ) -> Assignment:
        """Give a principal or a group a role, with all of the role's grants. ``unused_days``: it
        also stops after that many days without use, for a principal only."""
        if (principal is None) == (group_id is None):
            raise RoleError("assign a role to either a principal or a group")
        with self._store.unit() as conn:
            guard = self._permissions.guard(conn)
            made = self._assign(role_id, by, principal, group_id, ends_at, conn)
            if principal is None or unused_days is None:
                return made
            until = self._stops_unused(conn, made.id, principal, made.ends_at, unused_days)
            guard()
        return replace(made, ends_at=until)

    def _assign(
        self,
        role_id: str,
        by: Principal,
        principal: Principal | None,
        group_id: str | None,
        ends_at: datetime | None,
        conn: sqlite3.Connection,
    ) -> Assignment:
        role = self.role(role_id)
        if role is None:
            raise RoleError("unknown role")
        until = _end(ends_at)
        if principal is not None:
            self._check_giver(by, principal, role=True)
        else:
            group = self._existing_group(group_id or "")
            self._check_authority(by)
            if group.id in self._groups_of(by):
                raise RoleError("nobody assigns a role to a group they are in")
            # Everyone in the group gets the role: the giver must be able to give it to each.
            for member in self._principals_under(group):
                found = self._identities.get(member)
                if found is not None:
                    self._check_giver(by, found)
        self._check_hands_out(by, role, until)
        assignment = Assignment(
            "a_" + secrets.token_hex(8),
            role.id,
            principal.id if principal is not None else None,
            group_id,
            until,
            None,
        )
        guard = self._permissions.guard(conn)
        conn.execute(
            "INSERT INTO assignment (id, role, principal, grp, created_by, created_at,"
            " ends_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                assignment.id,
                role.id,
                assignment.principal,
                assignment.group,
                by.actor,
                utc_now(),
                assignment.ends_at,
            ),
        )
        guard()
        given.record(conn, assignment.id)
        return assignment

    def _check_hands_out(self, by: Principal, role: Role, until: str | None) -> None:
        if self._permissions.part_of(by, role.holder):
            raise RoleError("nobody hands out a role they fill")
        if self._permissions.touches_stand_in(by, role.holder):
            raise RoleError("a standing order never hands out a role its agent fills")
        self._check_holder(by, role.holder, until)

    def expired(self, principal: Principal) -> list[tuple[Assignment, Role]]:
        """The roles somebody had until an end that passed, and has in no other way now."""
        now = {role.id for _, role in self.live_roles(principal)}
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_ASSIGNMENT_COLUMNS} FROM assignment WHERE ended_at IS NULL"  # noqa: S608 (constant)
                " AND ends_at IS NOT NULL AND principal = ? ORDER BY ends_at DESC, id",
                (principal.id,),
            ).fetchall()
        found: dict[str, tuple[Assignment, Role]] = {}
        for given_ in map(_assignment, rows):
            role = self.role(given_.role)
            if role is not None and role.id not in now and ends.passed(given_.ends_at):
                found.setdefault(role.id, (given_, role))
        return list(found.values())

    def set_end(
        self,
        assignment_id: str,
        ends_at: datetime | None,
        *,
        by: Principal,
        unused_days: int | None = None,
    ) -> Assignment | None:
        """Let a role that somebody has end at another moment, or (None) not at all: also after it
        ended. Longer is checked as giving it now (ADR 0028 decision 29). None when nobody
        has it by this assignment, such as after somebody ended it."""
        until = _end(ends_at)
        with self._store.unit() as conn:
            found = self.assignment(assignment_id)
            role = self.role(found.role) if found else None
            who = self._identities.get(found.principal) if found and found.principal else None
            if found is None or role is None or who is None or found.ended_at is not None:
                return None
            self._check_authority(by)
            if who.id == by.id:
                raise RoleError("nobody changes how long they have a role themselves")
            rule = idle.of(conn, who.id).get(found.id)
            longer = idle.longer(found.ends_at, rule, until, unused_days)
            if longer:
                self._check_giver(by, who, role=True, again=role.active)
                self._check_hands_out(by, role, until)
            guard = self._permissions.guard(conn)
            until = self._stops_unused(conn, found.id, who, until, unused_days)
            guard()
            given.record(conn, found.id, changed=not longer)
        return replace(found, ends_at=until)

    @staticmethod
    def _stops_unused(
        conn: sqlite3.Connection,
        assignment_id: str,
        who: Principal,
        last: str | None,
        days: int | None,
    ) -> str | None:
        """Store how long somebody has a role and whether it stops without use; the end now."""
        if days is not None and idle.stays(conn, who.id):
            raise RoleError(idle.STAYS)
        until = idle.keep(conn, "role", assignment_id, who.id, last, days)
        conn.execute("UPDATE assignment SET ends_at = ? WHERE id = ?", (until, assignment_id))
        return until

    def count(self, assignment_id: str, *, by: Principal) -> bool:
        """Let a role that somebody has and that sleeps (from before rights added up) count
        along from now on (ADR 0028 decision 22): checked as giving it now. False when nobody
        has it by this assignment any more."""
        with self._store.unit() as conn:
            found = self.assignment(assignment_id)
            who = self._identities.get(found.principal) if found and found.principal else None
            role = self.role(found.role) if found else None
            if role is None or who is None or live_assignment(conn, assignment_id, who.id) is None:
                return False
            row = conn.execute(
                "SELECT adds_up FROM assignment WHERE id = ?", (assignment_id,)
            ).fetchone()
            if row[0]:
                return True
            self._check_giver(by, who, role=True)
            self._check_hands_out(by, role, found.ends_at if found else None)
            self._permissions.check_wakes(
                conn, who.id, self._permissions.holder_grants(role.holder)
            )
            conn.execute("UPDATE assignment SET adds_up = 1 WHERE id = ?", (assignment_id,))
            idle.move(conn, idle.due(conn, who.id, [assignment_id]))
            given.record(conn, assignment_id)
        return True

    def connect(
        self,
        role_id: str,
        name: str,
        *,
        by: Principal,
        days: int | ends.End,
        via: str | None = "bearer",
        sort: Sort | None = None,
        role_ends_at: datetime | None = None,
        role_unused_days: int | None = None,
    ) -> tuple[Principal, Assignment, str | None]:
        """Connect an AI service as a role (ADR 0003 decision 9): a new agent entity, its
        assignment of the role and one credential for it, in one step.

        This is the maintainer's connection flow, so the ban on assigning to one's own
        creation does not apply: only a person acting as themselves does it (the web
        layer also asks for a fresh browser session), never a role or an agent, so no
        role can make itself helpers. The person must hold every grant of the role and
        not fill it. Returns ``(entity, assignment, token)``; the token is shown once. With
        ``via=None`` no token is made: an OAuth grant is the credential (:mod:`mvd.core.oauth`).
        ``sort``: whether it is an AI or a program; an app that signs in is an AI.
        ``role_ends_at``: until when it has the role; ``days`` is about the token.
        """
        role = self.role(role_id)
        if role is None:
            raise RoleError("unknown role")
        if not role.active:
            raise RoleError("the role is disabled")
        self._check_connector(by)
        if self._permissions.part_of(by, role.holder):
            raise RoleError("nobody hands out a role they fill")
        if self._permissions.touches_stand_in(by, role.holder):
            raise RoleError("a standing order never hands out a role its agent fills")
        until = _end(role_ends_at)
        self._check_holder(by, role.holder, until)
        with self._store.unit() as conn:
            entity = self._new_agent(name, by, Sort.AI if via is None else sort)
            guard = self._permissions.guard(conn)
            assignment = Assignment(
                "a_" + secrets.token_hex(8), role.id, entity.id, None, until, None
            )
            conn.execute(
                "INSERT INTO assignment (id, role, principal, grp, created_by, created_at,"
                " ends_at) VALUES (?, ?, ?, NULL, ?, ?, ?)",
                (assignment.id, role.id, entity.id, by.actor, utc_now(), until),
            )
            given.record(conn, assignment.id)
            if role_unused_days is not None:
                self._stops_unused(conn, assignment.id, entity, until, role_unused_days)
            guard()
            if via is None:
                return entity, assignment, None
            if via == "url":
                self._permissions.check_address(entity.id)
            try:
                _, token = self._identities.issue_token(
                    entity.id, f"connection {role.name}", days, assignment=assignment.id, via=via
                )
            except IdentityError as exc:
                raise RoleError(str(exc)) from None
        return entity, assignment, token

    def connect_alone(
        self,
        name: str,
        *,
        by: Principal,
        days: int | ends.End,
        via: str | None = "bearer",
        sort: Sort | None = None,
    ) -> tuple[Principal, str | None]:
        """As :meth:`connect`, without a role (ADR 0028 decision 3): a new agent that has
        nothing yet and a key with which it acts as itself. The caller gives it single rights in
        the same transaction, each checked as any other."""
        self._check_connector(by)
        with self._store.unit():
            entity = self._new_agent(name, by, Sort.AI if via is None else sort)
            if via is None:
                return entity, None
            try:
                _, token = self._identities.issue_token(entity.id, "connection", days, via=via)
            except IdentityError as exc:
                raise RoleError(str(exc)) from None
        return entity, token

    def _check_connector(self, by: Principal) -> None:
        self._check_authority(by)
        if by.kind is not Kind.PERSON or by.standing is not None:
            # A standing order never makes new agents or credentials.
            raise RoleError("only a person connects a service to a role")

    def _new_agent(self, name: str, by: Principal, sort: Sort | None) -> Principal:
        try:
            return self._identities.add(name, Kind.AGENT, created_by=by.id, sort=sort)
        except NameTakenError as exc:
            raise RoleError(str(exc), exc.code, exc.about) from None
        except IdentityError as exc:
            raise RoleError(str(exc)) from None

    def end_assignment(self, assignment_id: str, *, by: Principal) -> bool:
        """End an assignment: every token bound to it stops at its next request. A role can
        also hold something back (ask an approval for what a single right gives freely): ending
        it is then checked as removing such a right is (:meth:`Permissions.revoke`).
        Earlier times that somebody had the role and that ended by themselves go too: nobody
        extends one of those to undo this."""
        self._check_authority(by)
        with self._store.unit() as conn:
            given = self.assignment(assignment_id)
            role = self.role(given.role) if given is not None else None
            if given is not None and role is not None:
                self._check_loosens(conn, by, given, role)
            done = conn.execute(
                "UPDATE assignment SET ended_at = ? WHERE id = ? AND ended_at IS NULL",
                (utc_now(), assignment_id),
            ).rowcount
            if done and given is not None and given.principal is not None:
                conn.execute(
                    "UPDATE assignment SET ended_at = ? WHERE role = ? AND principal = ?"
                    " AND ended_at IS NULL AND ends_at <= ?",
                    (utc_now(), given.role, given.principal, utc_now()),
                )
            return done > 0

    def assignment(self, assignment_id: str) -> Assignment | None:
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {_ASSIGNMENT_COLUMNS} FROM assignment WHERE id = ?",  # noqa: S608 (constant)
                (assignment_id,),
            ).fetchone()
        return _assignment(row) if row else None

    def assignments(self, role_id: str) -> list[Assignment]:
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_ASSIGNMENT_COLUMNS} FROM assignment WHERE role = ?"  # noqa: S608 (constant)
                " ORDER BY created_at, id",
                (role_id,),
            ).fetchall()
        return [_assignment(r) for r in rows]

    def live_roles(self, principal: Principal) -> list[tuple[Assignment, Role]]:
        """The assignments that give a principal a role right now, with the role."""
        with self._store.reading() as conn:
            groups = principal_groups(conn, principal.id)
            marks = ",".join("?" * len(groups))
            rows = conn.execute(
                f"SELECT {_ASSIGNMENT_COLUMNS} FROM assignment WHERE ended_at IS NULL"  # noqa: S608 (placeholders only)
                f" AND (principal = ? OR grp IN ({marks})) ORDER BY created_at, id",
                (principal.id, *groups),
            ).fetchall()
            live = [_assignment(r) for r in rows if live_assignment(conn, str(r[0]), principal.id)]
        return [(a, r) for a in live if (r := self.role(a.role)) is not None]

    def live_assignment_of(self, role_id: str, principal: Principal) -> Assignment | None:
        """The direct assignment (not through a group) that gives ``principal`` the role
        right now, if any: not ended, not past its end, the role active."""
        return next(
            (
                a
                for a, r in self.live_roles(principal)
                if r.id == role_id and a.principal == principal.id
            ),
            None,
        )

    def check_credential(
        self, role_id: str, *, by: Principal, assignment_id: str | None = None
    ) -> None:
        """Raise unless ``by`` may give out a credential for the role: the same rule as
        :meth:`connect` (an active role; a person acting as themselves who holds every
        grant of the role and does not fill it). Renewing a connection's token gives out
        the role's reach again, so it needs no less. With ``assignment_id`` that goes for
        every role given to the agent, since its token acts as all of them at once, and
        only the person who connected the agent does it (:meth:`_check_maker`)."""
        role = self.role(role_id)
        if role is None:
            raise RoleError("unknown role")
        if not role.active:
            raise RoleError("the role is disabled")
        self._check_authority(by)
        if by.kind is not Kind.PERSON or by.standing is not None:
            raise RoleError("only a person gives out a role's credential")
        holders = [role.holder]
        if assignment_id is not None:
            self._check_order_owner(by, assignment_id)
            self._check_connected(by, assignment_id)
            holders += self._sibling_roles(assignment_id)
        for holder in holders:
            if self._permissions.part_of(by, holder):
                raise RoleError("nobody hands out a role they fill")
            if self._permissions.touches_stand_in(by, holder):
                raise RoleError("a standing order never hands out a role its agent fills")
            self._check_holder(by, holder)
        if assignment_id is not None:
            self._check_singles(by, assignment_id)

    def check_way_in(self, agent: Principal, *, by: Principal, whole: bool = False) -> None:
        """Raise unless ``by`` may give this agent another way in: :meth:`check_credential` for
        one with a role; the same rule over everything it has for one without. ``whole``: the way
        in is bound to no role, so it does whatever the agent may, also by a group."""
        roles = self.live_roles_direct(agent)
        if roles:
            self.check_credential(roles[0][1], by=by, assignment_id=roles[0][0])
            if whole and not self._permissions.covers_all(by, agent):
                raise RoleError("you cannot hand out what you do not hold")
            return
        self._check_connector(by)
        self._check_maker(by, agent.id)
        self._check_rights(by, agent)
        for role_id in self.paused_roles(agent):  # counts again once it is resumed
            self._check_holder(by, Holder("role", role_id))
        if not self._permissions.covers_all(by, agent):  # what a group gives
            raise RoleError("you cannot hand out what you do not hold")

    def paused_roles(self, principal: Principal) -> list[str]:
        """The ids of the roles somebody was given directly that are switched off now."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT DISTINCT r.id FROM assignment a JOIN role r ON r.id = a.role"
                " WHERE a.principal = ? AND a.ended_at IS NULL AND r.active = 0"
                " AND (a.ends_at IS NULL OR a.ends_at > ?)",
                (principal.id, utc_now()),
            ).fetchall()
        return [str(r[0]) for r in rows]

    # -- checks -----------------------------------------------------------

    def _check_loosens(
        self, conn: sqlite3.Connection, by: Principal, gone: Assignment, role: Role
    ) -> None:
        """Raise when somebody may do something more freely without this assignment and ``by``
        may not give that."""
        strict = [
            g for g in self._permissions.holder_grants(role.holder) if g.mode is not Mode.FREE
        ]
        if not strict:
            return
        if gone.principal is not None:
            touched = [gone.principal]
        else:
            touched = sorted(self._principals_under(self._existing_group(gone.group or "")))
        for member in touched:
            who = self._identities.get(member)
            if who is None or live_assignment(conn, gone.id, who.id) is None:
                continue
            if gone.principal is not None and _sleeps(conn, gone.id, who):
                continue  # it holds nothing back: nobody acts with it
            left: list[Grant | HolderGrant] = list(self._permissions.grants_of(who.id))
            for group in principal_groups(conn, who.id):
                left += self._permissions.holder_grants(Holder("group", group))
            for _, other in self.live_roles(who):
                if other.id != role.id:
                    left += self._permissions.holder_grants(other.holder)
            left += self._permissions.of_everybody(who.id)
            opened = self._permissions.loosened(strict, left)
            if not opened:
                continue
            if by.standing is not None:
                raise RoleError("a standing order never ends a role that holds somebody back")
            if who.id == by.id:
                raise RoleError("nobody loosens their own grant")
            if not self._permissions.holds_all(by, opened):
                raise RoleError("you cannot loosen what you do not hold freely")

    def _check_authority(self, by: Principal) -> None:
        if not by.active or by.assignment is not None or by.restriction is not None:
            # Rights held through a role or a narrowed token are never handed on.
            raise RoleError("only a principal acting as itself hands out roles and groups")

    def _check_giver(
        self, by: Principal, receiver: Principal, *, role: bool = False, again: bool = False
    ) -> None:
        """``again``: it is about a role that the receiver still has or that ended by itself, so
        whoever connected it extends that one, also when nothing else is left."""
        self._check_authority(by)
        if self._identities.present(receiver.id) is None:
            raise RoleError("unknown principal")
        if by.id == receiver.id:
            raise RoleError("nobody gives themselves a role or a group")
        if by.standing is not None and by.standing.agent == receiver.id:
            raise RoleError("a standing order never gives its own agent a role or a group")
        if self._identities.created_by(receiver.id) == by.id and not (
            role and self._adds_to_connection(by, receiver, again)
        ):
            raise RoleError("nobody gives a role or a group to a principal they created")
        if by.standing is not None and self._identities.created_by(receiver.id) == (
            by.standing.agent
        ):
            raise RoleError("a standing order never gives a role to a principal its agent made")

    def _adds_to_connection(self, by: Principal, receiver: Principal, again: bool = False) -> bool:
        """Whether ``by`` adds a role to an AI connection it made itself (plan step 0c):
        the same exception as connecting it (a person acting as themselves, giving an
        agent that already fills a role or was given single rights), so one connection can
        carry several roles.
        Under a standing order the person's connections count too (the order is for this);
        the acting agent and what it made are refused before this. Groups stay out."""
        return (
            by.kind is Kind.PERSON
            and by.assignment is None
            and by.restriction is None
            and by.via is None
            and receiver.kind is Kind.AGENT
            and bool(
                again
                or self.live_roles_direct(receiver)
                or self._permissions.grants_of(receiver.id, adding=True)
            )
        )

    def live_roles_direct(self, principal: Principal) -> list[tuple[str, str, str]]:
        """The roles a principal fills directly right now (see :func:`direct_roles`)."""
        with self._store.reading() as conn:
            return direct_roles(conn, principal.id)

    def _check_order_owner(self, by: Principal, assignment_id: str) -> None:
        """An agent with a live standing order acts for the order's person, so only that
        person gives out a new credential for its assignment."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM standing_order WHERE assignment = ? AND ended_at IS NULL"
                " AND ends_at > ? AND person <> ? LIMIT 1",
                (assignment_id, utc_now(), by.id),
            ).fetchone()
        if row is not None:
            raise RoleError("only the person who gave this agent a standing order renews it")

    def _check_connected(self, by: Principal, assignment_id: str) -> None:
        """Whoever connected an agent may give it more roles later and a standing order,
        because nobody else has seen its key. So nobody else renews that key."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT principal FROM assignment WHERE id = ?", (assignment_id,)
            ).fetchone()
        if row and row[0]:
            self._check_maker(by, str(row[0]))

    def _check_maker(self, by: Principal, agent_id: str) -> None:
        """Only its maker gives this agent a key, while that is a person who can. For one that
        an agent or an import made, or whose maker was switched off, anybody who
        passes the other checks: else it could never get a key again."""
        maker = self._identities.created_by(agent_id)
        if maker is None or maker == by.id:
            return
        found = self._identities.get(maker)
        if found is not None and found.active and found.kind is Kind.PERSON:
            raise RoleError("only the person who connected this agent renews its key")

    def _check_singles(self, by: Principal, assignment_id: str) -> None:
        """The single rights that this key acts with (ADR 0028 decision 3): whoever sees it can
        use them, so they hold those as well."""
        given = self.assignment(assignment_id)
        agent = self._identities.get(given.principal) if given and given.principal else None
        if agent is not None:
            self._check_rights(by, agent)

    def _check_rights(self, by: Principal, agent: Principal) -> None:
        lacking = self._permissions.lacking(by, self._permissions.grants_of(agent.id, adding=True))
        if lacking:
            raise RoleError(
                f"you cannot hand out what you do not hold (agent {agent.name}:"
                f" {', '.join(lacking)})",
                "not_held",
                {"kind": "agent", "name": agent.name, "rights": lacking},
            )

    def _sibling_roles(self, assignment_id: str) -> list[Holder]:
        """Every role given directly to the principal of this assignment. A paused role
        counts: the token acts as it again once the role is resumed."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT DISTINCT other.role FROM assignment a"
                " JOIN assignment other ON other.principal = a.principal"
                " WHERE a.id = ? AND other.ended_at IS NULL"
                " AND (other.ends_at IS NULL OR other.ends_at > ?)",
                (assignment_id, utc_now()),
            ).fetchall()
        return [Holder("role", str(r[0])) for r in rows]

    def _check_covers(self, by: Principal, group_ids: list[str]) -> None:
        """``by`` holds every grant of these groups and of the roles assigned to them."""
        for group_id in group_ids:
            self._check_holder(by, Holder("group", group_id))
            with self._store.reading() as conn:
                roles = conn.execute(
                    "SELECT DISTINCT role FROM assignment WHERE grp = ? AND ended_at IS NULL",
                    (group_id,),
                ).fetchall()
            for (role_id,) in roles:
                if self._permissions.part_of(by, Holder("role", str(role_id))):
                    raise RoleError("nobody hands out a role they fill")
                if self._permissions.touches_stand_in(by, Holder("role", str(role_id))):
                    raise RoleError("a standing order never hands out a role its agent fills")
                self._check_holder(by, Holder("role", str(role_id)))

    def _check_holder(self, by: Principal, holder: Holder, until: str | None = None) -> None:
        lacking = self._permissions.lacking(
            by, self._permissions.holder_grants(holder), until=until
        )
        if lacking:
            of = self.role(holder.id) if holder.kind == "role" else self.group(holder.id)
            name = of.name if of is not None else holder.id
            raise RoleError(
                f"you cannot hand out what you do not hold ({holder.kind} {name}:"
                f" {', '.join(lacking)})",
                "not_held",
                {"kind": holder.kind, "name": name, "rights": lacking},
            )

    def _existing_group(self, group_id: str) -> Group:
        group = self.group(group_id)
        if group is None:
            raise RoleError("unknown group")
        return group

    def _groups_of(self, principal: Principal) -> list[str]:
        with self._store.reading() as conn:
            return principal_groups(conn, principal.id)

    def _umbrellas_over(self, group_id: str) -> list[str]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT umbrella FROM umbrella_member WHERE grp = ?", (group_id,)
            ).fetchall()
        return [str(r[0]) for r in rows]

    def _principals_under(self, group: Group) -> list[str]:
        if not group.umbrella:
            return self.members(group.id)
        return sorted({p for g in self.members(group.id) for p in self.members(g)})


def _name_used(text: str, name: str) -> RoleError:
    return RoleError(f"{text}: {name!r}", "name_used", {"name": name})


def _check_role_name(name: str) -> None:
    """A scope names a role by its id or its name, so a name never looks like an id."""
    _check_name(name)
    if re.fullmatch(r"r_[0-9a-f]{16}", name):
        raise RoleError(f"invalid name: {name!r}")


def _check_name(name: str) -> None:
    if not NAME.fullmatch(name):
        raise RoleError(f"invalid name: {name!r}")
