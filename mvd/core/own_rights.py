"""The rights a caller acts with, each with who gave it, when and how (``mvd_whoami``).

Only the caller's own. A right counts as decided by a person (``decided_by_person``) when a person
decided the grant and, for a right that comes with a role, also that this caller has the role:
either in a decision of its own, or because the caller filled the role already when the person
gave the role that right. Anything MVD cannot show reads as not decided: a right through a group
(who joins a group is not recorded this way) or one from before this was recorded.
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


def _role_decided(conn: sqlite3.Connection, assignment: str, grant_decided: str) -> bool:
    """Whether a person also decided that this caller has the role."""
    _, since, direct = _assignment(conn, assignment)
    if not direct:
        return False  # through a group
    found = given.of(conn, assignment)
    return (found is not None and found.decided_at is not None) or str(since) <= grant_decided


def _roles(conn: sqlite3.Connection, who: Principal) -> dict[str, tuple[str, list[str]]]:
    """``role id -> (name, assignments)`` of what the caller acts as, as
    :meth:`Permissions.effective_grants` counts them."""
    if who.assignment is None:
        return {}
    live = live_assignment(conn, who.assignment, who.id)
    if live is None:
        return {}
    found = {live[0]: (live[1], [who.assignment])}
    for assignment, role, name in direct_roles(conn, who.id):
        if assignment != who.assignment and name in who.roles:
            found.setdefault(role, (name, []))[1].append(assignment)
    return found


def rights(permissions: Permissions, who: Principal) -> dict[str, Any]:
    """``rights``: every grant the caller acts with. ``limit``: what its key leaves of them, or
    None. Nothing for who acts for somebody else: those are that person's rights."""
    if who.standing is not None or who.via is not None or who.within is not None:
        return {"rights": [], "limit": None}
    found: list[dict[str, Any]] = []
    with permissions.store.unit() as conn:  # one state, for the reads of ``permissions`` too

        def add(
            grant: Grant | HolderGrant, assignments: list[str] | None = None, **through: str
        ) -> None:
            table = "holder_grant" if isinstance(grant, HolderGrant) else "grant_entry"
            by, at = conn.execute(
                f"SELECT granted_by, granted_at FROM {table} WHERE id = ?",  # noqa: S608 (fixed)
                (grant.id,),
            ).fetchone()
            one = given.of(conn, grant.id)
            decided = one.decided_at if one is not None else None
            found.append(
                {
                    "role": through.get("role"),
                    "group": through.get("group"),
                    "template": grant.role,
                    "patterns": list(permissions.patterns(grant)),
                    "scope": grant.scope,
                    "except": list(grant.excluded),
                    "mode": grant.mode.value,
                    **_told(conn, one, str(by), str(at)),
                    "decided_by_person": decided is not None
                    and "group" not in through
                    and (
                        assignments is None
                        or any(_role_decided(conn, a, decided) for a in assignments)
                    ),
                }
            )

        if who.assignment is not None:
            for role, (name, assignments) in _roles(conn, who).items():
                for grant in permissions.holder_grants(Holder("role", role)):
                    add(grant, assignments, role=name)
        else:
            for own in permissions.grants(who):
                add(own)
            for group in principal_groups(conn, who.id):
                row = conn.execute(
                    "SELECT name FROM principal_group WHERE id = ?", (group,)
                ).fetchone()
                for grant in permissions.holder_grants(Holder("group", group)):
                    add(grant, group=str(row[0]))
    limit = who.restriction
    return {
        "rights": found,
        "limit": None
        if limit is None
        else {"patterns": list(limit.patterns), "scope": limit.scope, "also": list(limit.also)},
    }


def filled(permissions: Permissions, who: Principal) -> dict[str, dict[str, Any]]:
    """Per role the caller acts as (by name): who gave it that role, when and how."""
    with permissions.store.reading() as conn:
        found = {}
        for name, assignments in _roles(conn, who).values():
            by, at, _ = _assignment(conn, assignments[0])
            found[name] = _told(conn, given.of(conn, assignments[0]), str(by), str(at))
        return found
