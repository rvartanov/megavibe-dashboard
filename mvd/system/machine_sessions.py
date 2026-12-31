"""Sessions on a machine (ADR 0016 decision 7): any command as the role's own account (``ssh``)
or as root (``root``), for at most an hour.

Opening one is the permission check, with the grant's mode: with ``approve`` a person approves the
session once and not every command. Each command is an order like any other (``orders.py``): it is
checked again when the machine's agent claims it, and it ends with its session.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.permissions import Mode
from mvd.system import actions
from mvd.system.errors import RouteError, StateError
from mvd.system.machines import machine_name, scope
from mvd.system.orders import SESSION_COLUMNS, SESSION_SELECT, Orders, iso, limits, masked_text

RIGHTS = {"ssh": actions.MACHINE_SSH, "root": actions.MACHINE_ROOT}
MAX_MINUTES = 60
MAX_COMMAND = 16 * 1024  # bytes, as in the runner
MAX_SECONDS = 3600
# Line ends and tabs only: other control characters have no place in a command.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
SHOWN = (
    "id", "machine", "actor", "role", "right", "mode", "reason", "opened_at", "ends_at",
    "closed_at", "close_code",
)  # fmt: skip


class Sessions:
    """The sessions of the estate (table ``system_machine_session``)."""

    def __init__(self, core: Core, orders: Orders) -> None:
        self._core = core
        self._store = core.store
        self._orders = orders

    # -- opening --------------------------------------------------------------------------

    def check(self, who: Principal, machine: str, right: str, minutes: int) -> str:
        """The role that asks, or why this session cannot be opened."""
        access = self._orders.runner_access(machine)
        role = self._orders.role_for(who, RIGHTS[right], machine)
        if role is None:
            raise StateError("order_role_only")
        there = access["roles"].get(role)
        if there is None or right not in there["allow"]:
            raise StateError("order_not_allowed_there")
        if minutes > there["max_minutes"]:
            raise StateError("machine_session_too_long", str(there["max_minutes"]))
        return role

    def open(
        self, who: Principal, machine: str, right: str, minutes: int, reason: str
    ) -> dict[str, Any]:
        """Open a session; runs inside ``Core.perform`` under its right."""
        machine = machine_name(machine)
        if who.within is not None:
            raise StateError("order_role_only")  # a session does not remember for whom it is
        role = self.check(who, machine, right, minutes)
        name = RIGHTS[right]
        mode = self._core.permissions.mode(who, name, scope(machine)) or Mode.APPROVE
        session = "ms_" + secrets.token_hex(8)
        with self._store.unit() as conn:
            if self._orders.is_stopped(conn):
                raise StateError("machines_stopped")
            now = self._orders.now()
            if right == "root" and self._root_open(conn, machine, now):
                raise StateError("machine_session_busy")
            conn.execute(
                "INSERT INTO system_machine_session (id, machine, principal, assignment, token,"
                " roles, restriction, actor, role, right, mode, reason, opened_at, ends_at,"
                " grant_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session,
                    machine,
                    who.id,
                    who.assignment,
                    who.token,
                    self._orders.roles_of(who),
                    limits(who),
                    who.actor,
                    role,
                    name,
                    mode.value,
                    masked_text(reason),
                    iso(now),
                    iso(now + timedelta(minutes=minutes)),
                    self._orders.grants_of(role, name, machine)[0],
                ),
            )
        return self._get(session)

    def _root_open(self, conn: sqlite3.Connection, machine: str, now: datetime) -> bool:
        """Whether someone is root there now. A session whose right has ended does not count,
        and is closed here."""
        rows = conn.execute(
            SESSION_SELECT + " WHERE machine = ? AND right = ? AND closed_at IS NULL"
            " AND ends_at > ?",
            (machine, actions.MACHINE_ROOT, iso(now)),
        ).fetchall()
        for row in rows:
            found = dict(zip(SESSION_COLUMNS, row, strict=True))
            if self._orders.session_ended(conn, found, now) is None:
                return True
        return False

    # -- using ----------------------------------------------------------------------------

    def _get(self, session: str) -> dict[str, Any]:
        with self._store.reading() as conn:
            row = conn.execute(SESSION_SELECT + " WHERE id = ?", (session,)).fetchone()
        if row is None:
            raise StateError("machine_session_unknown")
        return dict(zip(SESSION_COLUMNS, row, strict=True))

    def own(self, who: Principal, session: str) -> dict[str, Any]:
        """A session of the entity itself, as with orders; others learn nothing of it."""
        found = self._get(session)
        asked = (found["principal"], found["assignment"], found["restriction"])
        if asked != (who.id, who.assignment, limits(who)):
            raise StateError("machine_session_unknown")
        return found

    def run(self, who: Principal, session: str, command: str, seconds: int) -> dict[str, Any]:
        """Put a command in line. The session is what allows it: the right behind it is looked
        at now and again when the machine fetches the command, but not asked for again."""
        if (
            not command.strip()
            or _CONTROL.search(command)
            or len(command.encode("utf-8", "replace")) > MAX_COMMAND
            or not 1 <= seconds <= MAX_SECONDS
        ):
            raise RouteError("machine_command_invalid")
        found = self.own(who, session)
        if who.via or who.standing or who.within is not None:
            raise StateError("order_role_only")
        access = self._orders.runner_access(found["machine"])
        with self._store.unit() as conn:
            why = self._orders.session_ended(conn, found, self._orders.now())
            if why is not None:
                raise StateError("machine_session_ended", why)
            order = self._orders.add_command(conn, who, found, command, seconds, access["policy"])
            digest = hashlib.sha256(command.encode("utf-8")).hexdigest()
            self._core.audit.append(
                who.actor,
                found["right"],
                f"{scope(found['machine'])} session={session} order={order} command={digest}",
                "ok",
            )
        return self._orders.own(who, order)

    # -- ending ---------------------------------------------------------------------------

    def close(self, who: Principal, session: str) -> dict[str, Any]:
        """End an own session: what waits is not started, what runs is told to stop."""
        found = self.own(who, session)
        with self._store.unit() as conn:
            if self._close(conn, session, "closed"):
                self._core.audit.append(
                    who.actor,
                    found["right"],
                    f"{scope(found['machine'])} session={session} closed",
                    "ok",
                )
        return self._get(session)

    def _close(self, conn: sqlite3.Connection, session: str, code: str) -> bool:
        return (
            conn.execute(
                "UPDATE system_machine_session SET closed_at = ?, close_code = ?"
                " WHERE id = ? AND closed_at IS NULL AND ends_at > ?",
                (iso(self._orders.now()), code, session, iso(self._orders.now())),
            ).rowcount
            > 0
        )

    # -- reading --------------------------------------------------------------------------

    def shown(self, row: dict[str, Any]) -> dict[str, Any]:
        found = {name: row[name] for name in SHOWN}
        found["right"] = row["right"].rsplit(".", 1)[1]
        found["open"] = False
        if row["closed_at"] is None:
            with self._store.unit() as conn:  # the check of rights reads in steps of its own
                why = self._orders.session_ended(conn, row, self._orders.now())
            found["open"] = why is None
            found["close_code"] = why
        return found

    def log(self, machine: str, before: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._store.reading() as conn:
            rows = conn.execute(
                SESSION_SELECT + " WHERE machine = ? AND opened_at < ?"
                " ORDER BY opened_at DESC LIMIT ?",
                (machine_name(machine), before or "9999", limit),
            ).fetchall()
        return [self.shown(dict(zip(SESSION_COLUMNS, row, strict=True))) for row in rows]

    def offered(self, who: Principal, machine: str) -> list[dict[str, Any]]:
        """Which sessions ``who`` may open on a machine now."""
        access = self._orders.access(machine)
        found = []
        for right, name in RIGHTS.items() if access is not None else ():
            role = self._orders.role_for(who, name, machine)
            there = access["roles"].get(role) if access is not None and role is not None else None
            why = None
            if role is None:
                why = "order_role_only"
            elif there is None or right not in there["allow"]:
                why = "order_not_allowed_there"
            mode = self._core.permissions.mode(who, name, scope(machine))
            found.append(
                {
                    "right": right,
                    "usable": why is None and mode is not None,
                    "why_not": why,
                    "needs_approval": why is None and mode is Mode.APPROVE,
                    "max_minutes": None if there is None else there["max_minutes"],
                }
            )
        return found
