"""Standing orders (plan step 0b, issue #109): a person lets a role change roles and grants
for them, without an approval per change.

A person signs in with a passkey and gives one role a standing order for some of
:data:`ORDERABLE` (changing roles and assignments, changing grants), for at most
:data:`MAX_DAYS` days. An agent that fills the role then sends ``MVD-For: <person>`` with
its own token, and acts as that person for those actions only:

- with the person's rights, read fresh: never wider than the person holds now, and only
  while the person still holds every ordered action in mode ``free`` themselves;
- every change in mode ``report`` (listed for the person afterwards), never ``approve``:
  the order is the person's decision;
- never on itself: no role or grant for the acting agent, no role it fills, no group it
  is in, and no new agents or credentials (:mod:`mvd.core.roles`, :mod:`mvd.core.permissions`).

The person ends an order at any time; ending or disabling the person ends its use.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from mvd.core.identity import Identities, Kind, Principal, Standing
from mvd.core.permissions import Mode, Permissions
from mvd.core.roles import Roles
from mvd.core.storage import Store, utc_now

# What a standing order can cover: the person-decides actions on roles and grants.
ORDERABLE = ("core.role.manage", "core.grant.manage")
# Reads the acting agent needs to find what it changes.
READS = ("core.role.read", "core.principal.read")
MAX_DAYS = 90
HEADER = "MVD-For"
# The only routes a standing order reaches: roles, assignments and grants, and the reads
# needed to find them. Everything else (tokens, sessions, MCP, the person's own shortcuts)
# is refused before any route runs.
ROUTES: tuple[tuple[frozenset[str], re.Pattern[str]], ...] = (
    (frozenset({"GET"}), re.compile(r"/api/core/(principals|roles|actions)")),
    (frozenset({"GET", "POST"}), re.compile(r"/api/core/principals/[^/]+/grants")),
    (frozenset({"PUT"}), re.compile(r"/api/core/grants/[^/]+/mode")),
    (frozenset({"DELETE"}), re.compile(r"/api/core/grants/[^/]+")),
    (
        frozenset({"GET", "POST", "PUT", "DELETE"}),
        re.compile(r"/api/core/estate/(roles|groups|assignments|umbrellas)(/[^/]+)*"),
    ),
)


def route_allowed(method: str, path: str) -> bool:
    """Whether a request may be made under a standing order."""
    return any(method in methods and rx.fullmatch(path) for methods, rx in ROUTES)


class StandingError(ValueError):
    """A standing order that cannot be given, used or ended as asked."""


@dataclass(frozen=True)
class StandingOrder:
    id: str
    person: str
    role: str
    assignment: str
    actions: tuple[str, ...]
    created_at: str
    ends_at: str
    ended_at: str | None
    ended_by: str | None

    @property
    def live(self) -> bool:
        return self.ended_at is None and datetime.fromisoformat(self.ends_at) > datetime.now(UTC)


_COLUMNS = "id, person, role, assignment, actions, created_at, ends_at, ended_at, ended_by"


def _order(row: tuple[object, ...]) -> StandingOrder:
    return StandingOrder(
        str(row[0]),
        str(row[1]),
        str(row[2]),
        str(row[3]),
        tuple(str(row[4]).split()),
        str(row[5]),
        str(row[6]),
        None if row[7] is None else str(row[7]),
        None if row[8] is None else str(row[8]),
    )


class StandingOrders:
    def __init__(
        self, store: Store, identities: Identities, permissions: Permissions, roles: Roles
    ) -> None:
        self._store = store
        self._identities = identities
        self._permissions = permissions
        self._roles = roles

    def _holds_free(self, person: Principal, actions: tuple[str, ...]) -> bool:
        return all(self._permissions.mode(person, a, None) is Mode.FREE for a in actions)

    def give(
        self, person: Principal, assignment_id: str, actions: list[str], days: int
    ) -> StandingOrder:
        """``person`` (acting as themselves) gives the agent of one assignment a standing
        order. The order is pinned to that assignment: another agent connected to the same
        role, before or after, never acts on it."""
        wanted = tuple(sorted(set(actions)))
        if not wanted or any(a not in ORDERABLE for a in wanted):
            raise StandingError("choose from: " + ", ".join(ORDERABLE))
        if not 1 <= days <= MAX_DAYS:
            raise StandingError(f"an order lasts 1 to {MAX_DAYS} days")
        if (
            person.kind is not Kind.PERSON
            or person.assignment is not None
            or person.restriction is not None
            or person.via is not None
            or person.standing is not None
        ):
            raise StandingError("only a person acting as themselves gives a standing order")
        assignment = self._roles.assignment(assignment_id)
        filler = (
            self._identities.get(assignment.principal)
            if assignment is not None and assignment.principal is not None
            else None
        )
        if (
            assignment is None
            or assignment.ended_at is not None
            or (
                assignment.ends_at is not None
                and datetime.fromisoformat(assignment.ends_at) <= datetime.now(UTC)
            )
            or filler is None
            or filler.kind is not Kind.AGENT
            or not filler.active
        ):
            raise StandingError("choose an agent that fills a role now")
        if self._identities.created_by(filler.id) != person.id:
            # Whoever connected the agent saw its token: only an agent you connected
            # yourself carries your order.
            raise StandingError("choose an agent you connected yourself")
        role = self._roles.role(assignment.role)
        if role is None or not role.active:
            raise StandingError("unknown or disabled role")
        if self._permissions.part_of(person, role.holder):
            raise StandingError("nobody gives a standing order to a role they fill")
        if not self._holds_free(person, wanted):
            raise StandingError("you can only order what you may do yourself without approval")
        now = datetime.now(UTC)
        order = StandingOrder(
            "so_" + secrets.token_hex(8),
            person.id,
            role.id,
            assignment.id,
            wanted,
            utc_now(),
            (now + timedelta(days=days)).isoformat(timespec="seconds"),
            None,
            None,
        )
        with self._store.transaction() as conn:
            # A new order to the same agent replaces the person's earlier one.
            conn.execute(
                "UPDATE standing_order SET ended_at = ?, ended_by = ?"
                " WHERE person = ? AND assignment = ? AND ended_at IS NULL",
                (order.created_at, person.actor, person.id, assignment.id),
            )
            conn.execute(
                f"INSERT INTO standing_order ({_COLUMNS})"  # noqa: S608 (constant)
                " VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
                (
                    order.id,
                    order.person,
                    order.role,
                    order.assignment,
                    " ".join(wanted),
                    order.created_at,
                    order.ends_at,
                ),
            )
        return order

    def get(self, order_id: str) -> StandingOrder | None:
        with self._store.reading() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM standing_order WHERE id = ?",  # noqa: S608 (constant)
                (order_id,),
            ).fetchone()
        return _order(row) if row else None

    def of_person(self, person_id: str) -> list[StandingOrder]:
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM standing_order"  # noqa: S608 (constant)
                " WHERE person = ? AND ended_at IS NULL ORDER BY created_at DESC",
                (person_id,),
            ).fetchall()
            # Every order not yet ended is listed, so it can always be seen and ended;
            # only the history of ended orders is limited.
            rows += conn.execute(
                f"SELECT {_COLUMNS} FROM standing_order"  # noqa: S608 (constant)
                " WHERE person = ? AND ended_at IS NOT NULL"
                " ORDER BY created_at DESC LIMIT 50",
                (person_id,),
            ).fetchall()
        return [_order(r) for r in rows]

    def to_role(self, role_id: str) -> list[StandingOrder]:
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM standing_order"  # noqa: S608 (constant)
                " WHERE role = ? AND ended_at IS NULL ORDER BY created_at",
                (role_id,),
            ).fetchall()
        return [o for o in (_order(r) for r in rows) if o.live]

    def end(self, order_id: str, by: Principal) -> StandingOrder:
        """The person who gave the order ends it."""
        found = self.get(order_id)
        if found is None or found.person != by.id or by.standing is not None:
            raise StandingError("no standing order of yours with this id")
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE standing_order SET ended_at = ?, ended_by = ?"
                " WHERE id = ? AND ended_at IS NULL",
                (utc_now(), by.actor, order_id),
            )
        ended = self.get(order_id)
        assert ended is not None  # noqa: S101 (just read)
        return ended

    def act_for(self, agent: Principal, person_name: str) -> Principal:
        """The principal through which ``agent`` (a role, by its assignment token) acts for
        the person named ``person_name`` under a live order to that role."""
        if (
            agent.kind is not Kind.AGENT
            or agent.assignment is None
            or agent.restriction is not None
            or agent.via is not None
        ):
            raise StandingError("only an agent acting as a role uses a standing order")
        person = self._identities.by_name(person_name)
        role = self._roles.role_by_name(agent.role or "")
        if person is None or not person.active or person.kind is not Kind.PERSON or role is None:
            raise StandingError("no standing order for this role from this person")
        orders = [
            o
            for o in self.to_role(role.id)
            if o.person == person.id and o.assignment == agent.assignment
        ]
        if not orders:
            raise StandingError("no standing order for this role from this person")
        order = orders[-1]
        if not self._holds_free(person, order.actions):
            # The person no longer may do it without approval: the order cannot either.
            raise StandingError("the person no longer holds what the order covers")
        return replace(
            person,
            standing=Standing(order.id, agent.id, agent.actor, order.actions + READS),
        )
