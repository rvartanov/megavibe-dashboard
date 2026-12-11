"""The one permission model: role templates and grants over registered actions.

- A **role template** is a named set of action patterns (``monitoring.*``,
  ``docs.page.read``). Domains contribute templates for their own actions;
  core adds the cross-domain ones (``viewer``, ``admin``).
- A **grant** gives a principal either a role or a single action pattern,
  optionally limited to a **scope** (for example a secrets folder or one
  monitored service). A grant without a scope covers every object.
- The answer is deny unless some grant covers the action and the object.

``*.read`` covers read actions only. A ``risky`` action is covered only by a
pattern that names it exactly, never by ``*`` or ``domain.*``, so no template
or wildcard hands out risky actions by accident.

Nobody can grant more than they hold: every action a new grant covers must
already be allowed to the granter at the same or a wider scope, and nobody
grants to themselves. Only ``bootstrap`` (the first administrator, created by
``mvd init``) skips that check.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass

from mvd.core.actions import ActionRegistry, Risk, UnknownActionError, pattern_matches
from mvd.core.identity import Principal
from mvd.core.storage import Migration, Schema, Store, utc_now

# Patterns beyond exact names and "prefix.*": every action, and every read action.
SPECIAL = ("*", "*.read")
# A scope is "type:path", path segments separated by "/"; no empty, "." or ".." segment.
_SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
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
    ),
)


@dataclass(frozen=True)
class RoleTemplate:
    """A named bundle of action patterns. ``label`` is an i18n key."""

    name: str
    label: str
    patterns: tuple[str, ...]


@dataclass(frozen=True)
class Grant:
    id: str
    principal: str
    role: str | None
    pattern: str | None
    scope: str | None


class GrantError(ValueError):
    """A grant request is not acceptable."""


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


def _scope_covers(grant_scope: str | None, scope: str | None) -> bool:
    if grant_scope is None:
        return True
    if scope is None:
        return False
    return scope == grant_scope or scope.startswith(grant_scope + "/")


def valid_scope(scope: str) -> bool:
    return len(scope) <= 200 and SCOPE.fullmatch(scope) is not None and ".." not in scope.split("/")


class Permissions:
    """Grants in one store, checked against the action registry."""

    def __init__(self, store: Store, actions: ActionRegistry) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the permissions schema")
        self._store = store
        self._actions = actions
        self._roles: dict[str, RoleTemplate] = {}
        self.add_roles(CORE_ROLES)

    # -- role templates ---------------------------------------------------

    def add_roles(self, roles: Iterable[RoleTemplate]) -> None:
        for role in roles:
            if role.name in self._roles:
                raise ValueError(f"role template {role.name} is registered twice")
            self._roles[role.name] = role

    def roles(self) -> list[RoleTemplate]:
        return sorted(self._roles.values(), key=lambda r: r.name)

    # -- grants -----------------------------------------------------------

    def grant(
        self,
        principal: Principal,
        *,
        by: Principal,
        role: str | None = None,
        pattern: str | None = None,
        scope: str | None = None,
        bootstrap: bool = False,
    ) -> Grant:
        if (role is None) == (pattern is None):
            raise GrantError("give either a role or an action pattern")
        if role is not None and role not in self._roles:
            raise GrantError(f"unknown role template: {role}")
        if pattern is not None and pattern not in SPECIAL and not self._actions.matching(pattern):
            raise GrantError(f"pattern matches no action: {pattern}")
        if scope is not None and not valid_scope(scope):
            raise GrantError("invalid scope")
        if not bootstrap:
            if by.id == principal.id:
                raise GrantError("nobody grants rights to themselves")
            patterns = self._roles[role].patterns if role is not None else (pattern or "",)
            for action in self._actions:
                if any(_covers(p, action.name, action.risk) for p in patterns) and not self.allowed(
                    by, action.name, scope
                ):
                    raise GrantError(f"you cannot grant what you do not hold: {action.name}")
        grant = Grant("g_" + secrets.token_hex(8), principal.id, role, pattern, scope)
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO grant_entry (id, principal, role, pattern, scope, granted_by,"
                " granted_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (grant.id, principal.id, role, pattern, scope, by.actor, utc_now()),
            )
        return grant

    def revoke(self, grant_id: str) -> bool:
        with self._store.transaction() as conn:
            return conn.execute("DELETE FROM grant_entry WHERE id = ?", (grant_id,)).rowcount > 0

    def covers_all(self, holder: Principal, other: Principal) -> bool:
        """Whether ``holder`` may do everything ``other`` may (unscoped view)."""
        mine = set(self.allowed_actions(holder))
        return set(self.allowed_actions(other)) <= mine

    def grants(self, principal: Principal) -> list[Grant]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, principal, role, pattern, scope FROM grant_entry"
                " WHERE principal = ? ORDER BY granted_at, id",
                (principal.id,),
            ).fetchall()
        return [Grant(str(r[0]), str(r[1]), r[2], r[3], r[4]) for r in rows]

    # -- the check --------------------------------------------------------

    def allowed(self, principal: Principal, action: str, scope: str | None = None) -> bool:
        """Whether ``principal`` may do ``action`` on the object ``scope``."""
        if not principal.active:
            return False
        try:
            registered = self._actions.get(action)
        except UnknownActionError:
            return False
        for grant in self.grants(principal):
            if not _scope_covers(grant.scope, scope):
                continue
            if any(_covers(p, registered.name, registered.risk) for p in self._patterns(grant)):
                return True
        return False

    def _patterns(self, grant: Grant) -> tuple[str, ...]:
        if grant.pattern is not None:
            return (grant.pattern,)
        template = self._roles.get(grant.role or "")
        return template.patterns if template else ()

    def allowed_actions(self, principal: Principal) -> list[str]:
        """Every action name the principal may do on some object."""
        if not principal.active:
            return []
        patterns = [p for g in self.grants(principal) for p in self._patterns(g)]
        return [a.name for a in self._actions if any(_covers(p, a.name, a.risk) for p in patterns)]
