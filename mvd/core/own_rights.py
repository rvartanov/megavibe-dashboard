"""The rights a caller acts with, each with who gave it, when and how (``mvd_whoami``).

Only the caller's own. A right counts as decided by a person (``decided_by_person``) when a person
decided the grant and, for a right that comes with a role, also that this caller has the role:
in a decision of its own, in the yes that showed who fills the role, or because the caller filled
the role already when it got that right, before MVD recorded how. Anything MVD cannot show reads
as not decided: a right through a group (who joins a group is not recorded this way) or one from
before this was recorded.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from mvd.core import given
from mvd.core.identity import Principal, direct_roles, live_assignment, principal_groups
from mvd.core.permissions import Grant, Holder, HolderGrant, Permissions


def _told(conn: sqlite3.Connection, found: given.Given | None, by: str, at: str) -> dict[str, Any]:
    """The fields that say who, when and how; ``by`` and ``at`` as the record itself has them."""
    if found is None:
        return {"given_at": at, "given_by": by, "how": given.NOT_RECORDED, "confirmed_at": None}
    row = conn.execute("SELECT kind, name FROM principal WHERE id = ?", (found.person,)).fetchone()
    return {
        "given_at": found.at,
        "given_by": f"{row[0]}:{row[1]}" if row else by,
        "how": found.way.value,
        "confirmed_at": found.confirmed_at,
    }


def _assignment(conn: sqlite3.Connection, assignment: str) -> tuple[Any, ...]:
    row = conn.execute(
        "SELECT created_by, created_at, principal IS NOT NULL FROM assignment WHERE id = ?",
        (assignment,),
    ).fetchone()
    return tuple(row)


def _role_decided(conn: sqlite3.Connection, assignment: str, grant: given.Given) -> bool:
    """Whether a person also decided that this caller has the role, for a grant a person decided."""
    _, since, direct = _assignment(conn, assignment)
    if not direct:
        return False  # through a group
    found = given.of(conn, assignment)
    if found is not None and found.decided_at is not None:
        return True
    if grant.confirmed_at is not None:
        return str(since) <= grant.confirmed_at  # the yes showed who fills the role
    # From before this was recorded, and there when a person gave the role the right. A later
    # change of its mode does not count: that says nothing about who fills the role.
    return found is None and grant.first_at is not None and str(since) <= grant.first_at


def _roles(conn: sqlite3.Connection, who: Principal) -> dict[str, tuple[str, list[str]]]:
    """``role id -> (name, assignments)`` of what the caller acts as, as
    :meth:`Permissions.effective_grants` counts them."""
    found: dict[str, tuple[str, list[str]]] = {}
    if who.assignment is None:
        for assignment, role, name in direct_roles(conn, who.id, adding=True):
            found.setdefault(role, (name, []))[1].append(assignment)
        return found
    live = live_assignment(conn, who.assignment, who.id)
    if live is None:
        return {}
    found[live[0]] = (live[1], [who.assignment])
    for assignment, role, name in direct_roles(conn, who.id):
        if assignment != who.assignment and name in who.roles:
            found.setdefault(role, (name, []))[1].append(assignment)
    return found


def rights(permissions: Permissions, who: Principal) -> dict[str, Any]:
    """``rights``: every grant the caller acts with, as far as its key reaches them. ``limit``:
    what that key allows, or None. Nothing for who acts for somebody else: those are that
    person's rights."""
    if who.standing is not None or who.via is not None or who.within is not None:
        return {"rights": [], "limit": None}
    held: list[tuple[Grant | HolderGrant, dict[str, str], list[str] | None]] = []
    with permissions.store.reading() as conn:
        roles = _roles(conn, who)
    for role, (name, assignments) in roles.items():
        for grant in permissions.holder_grants(Holder("role", role)):
            held.append((grant, {"role": name}, assignments))
    if who.assignment is None or who.adds:
        singles = permissions.grants_of(who.id, adding=who.assignment is not None)
        held += [(own, {}, None) for own in singles]
    if who.assignment is None:
        with permissions.store.reading() as conn:
            groups = [
                (g, str(conn.execute(_GROUP_NAME, (g,)).fetchone()[0]))
                for g in principal_groups(conn, who.id)
            ]
        for group, name in groups:
            for grant in permissions.holder_grants(Holder("group", group)):
                held.append((grant, {"group": name}, None))
    limit = who.restriction
    if limit is not None:
        held = [h for h in held if permissions.reaches_limit(h[0], limit)]
    with permissions.store.reading() as conn:
        found = [one for h in held if (one := _one(conn, permissions, *h)) is not None]
    return {
        "rights": found,
        "limit": None
        if limit is None
        else {"patterns": list(limit.patterns), "scope": limit.scope, "also": list(limit.also)},
    }


_GROUP_NAME = "SELECT name FROM principal_group WHERE id = ?"


def _one(
    conn: sqlite3.Connection,
    permissions: Permissions,
    grant: Grant | HolderGrant,
    through: dict[str, str],
    assignments: list[str] | None,
) -> dict[str, Any] | None:
    """One right as the caller reads it; None when it was taken away just now."""
    table = "holder_grant" if isinstance(grant, HolderGrant) else "grant_entry"
    row = conn.execute(
        f"SELECT granted_by, granted_at, mode, scope FROM {table} WHERE id = ?",  # noqa: S608 (fixed)
        (grant.id,),
    ).fetchone()
    if row is None:
        return None
    by, at = str(row[0]), str(row[1])
    one = given.of(conn, grant.id)
    decided = (
        one is not None
        and one.decided_at is not None
        and one.first_at is not None
        and "group" not in through
        and (assignments is None or any(_role_decided(conn, a, one) for a in assignments))
    )
    return {
        "role": through.get("role"),
        "group": through.get("group"),
        "template": grant.role,
        "patterns": list(permissions.patterns(grant)),
        "scope": row[3],
        "except": list(grant.excluded),
        "mode": str(row[2]),
        **_told(conn, one, by, at),
        "decided_by_person": decided,
    }


def filled(permissions: Permissions, who: Principal) -> dict[str, dict[str, Any]]:
    """Per role the caller acts as (by name): who gave it that role, when and how."""
    with permissions.store.reading() as conn:
        found = {}
        for name, assignments in _roles(conn, who).values():
            by, at, _ = _assignment(conn, assignments[0])
            found[name] = _told(conn, given.of(conn, assignments[0]), str(by), str(at))
        return found
