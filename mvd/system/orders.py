"""Orders for a machine (ADR 0016 step 2): a role asks, the machine's agent fetches.

An entity acting as a role asks for one of the actions a machine has. The order waits until that
machine's agent claims it. At that moment, in one transaction, everything is checked again (the
entity, its assignment, the grant on this machine, the stop on all orders), the order gets its
number and its line in the audit chain, and only then MVD signs it. The runner on the machine
trusts that signature and its own files, not the agent that carries the order.

What an order may do is limited three times: by the grant, by the machine's own policy (which MVD
only reads) and by the machine's action file. The audit chain gets no parameters, only a digest;
the order log here keeps them for a year, with values that look like secrets masked. Output stays
on the machine: MVD holds it in memory for ten minutes for the entity that asked.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mvd.core.approvals import MASK, SECRET_KEY
from mvd.core.context import Core
from mvd.core.identity import Principal, Restriction, acting_roles, live_assignment
from mvd.core.oidc import KeyFileError, read_or_make_wrap_key
from mvd.core.permissions import Mode
from mvd.system import actions
from mvd.system.errors import RouteError, StateError
from mvd.system.machines import machine_name, scope

KEY_FILE = "machine-order.key"
# The same bytes as in the runner (``mvd_agent.runner.orders``); a test holds them together.
CONTEXT = b"mvd machine order v1\n"
RIGHTS = {"actions": actions.MACHINE_ACTIONS, "sudo": actions.MACHINE_SUDO}

WAIT_FOR_AGENT = timedelta(minutes=5)  # an order nobody fetches ends by itself
RESULT_GRACE = timedelta(minutes=2)  # after the action's own time limit
STOP_AGAIN = timedelta(seconds=30)
OFFER_AGAIN = timedelta(seconds=10)
KEEP = timedelta(days=365)
MAX_OPEN = 20  # per machine
MAX_OWN = 10  # of those, per entity
MAX_VALUE = 200
MAX_REASON = 500
OUTPUT_SECONDS = 600
MAX_OUTPUTS = 32 * 1024 * 1024

WAITING, RUNNING, LOST = "waiting", "running", "lost"
SECRET_VALUE = re.compile(r"(?i)(mvd_|gh[a-z]_|github_pat_|sk-|xox[a-z]-|eyJ|AKIA|BEGIN )")

COLUMNS = (
    "id", "machine", "number", "status", "code", "principal", "assignment", "token",
    "roles",
    "restriction", "actor", "role", "right", "mode", "reason", "action", "action_digest",
    "policy_digest", "parameters", "seconds", "created_at", "claimed_at", "offered_at",
    "taken_at", "finished_at", "stop_asked_at", "stop_sent_at", "exit_code", "output_size",
    "output_digest",
)  # fmt: skip
SELECT = f"SELECT {', '.join(COLUMNS)} FROM system_order"  # noqa: S608 (fixed column names)
# What the log and the entity see: not the ids behind the actor, nor the inner bookkeeping.
SHOWN = (
    "id", "machine", "number", "status", "code", "actor", "role", "right", "mode", "reason",
    "action", "seconds", "created_at", "claimed_at", "finished_at", "stop_asked_at", "exit_code",
    "output_size", "output_digest",
)  # fmt: skip


def _iso(when: datetime) -> str:
    return when.isoformat(timespec="microseconds")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _masked(parameters: dict[str, str]) -> dict[str, str]:
    return {
        name: MASK if SECRET_KEY.search(name) or SECRET_VALUE.search(value) else value
        for name, value in parameters.items()
    }


def _masked_text(text: str) -> str:
    return " ".join(MASK if SECRET_VALUE.search(word) else word for word in text.split(" "))


def _limits(who: Principal) -> str | None:
    limit = who.restriction
    return None if limit is None else json.dumps([limit.patterns, limit.scope])


class OrderKey:
    """The Ed25519 key that signs orders and nothing else: a private file next to the database,
    never in it, so never in a backup of it. Made on first use."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> Ed25519PrivateKey:
        try:
            return Ed25519PrivateKey.from_private_bytes(read_or_make_wrap_key(self._path))
        except (KeyFileError, OSError):
            raise StateError("order_key_unusable") from None

    def public(self) -> str:
        """One line of base64, as an operator puts it in ``order-key.pub`` on a machine."""
        return base64.b64encode(self.load().public_key().public_bytes_raw()).decode("ascii")

    @staticmethod
    def sign(key: Ed25519PrivateKey, payload: dict[str, Any]) -> dict[str, str]:
        body = _canonical(payload).encode("utf-8")
        return {"payload": _b64u(body), "signature": _b64u(key.sign(CONTEXT + body))}


class Outputs:
    """What commands wrote, in memory only and for ten minutes, so it reaches no backup."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._held: dict[str, tuple[float, bytes, bool]] = {}

    def _tidy(self) -> None:
        now = self._clock()
        self._held = {k: v for k, v in self._held.items() if v[0] > now}

    def put(self, order: str, output: bytes, truncated: bool) -> None:
        with self._lock:
            self._tidy()
            self._held[order] = (self._clock() + OUTPUT_SECONDS, output, truncated)
            while len(self._held) > 1 and sum(len(v[1]) for v in self._held.values()) > MAX_OUTPUTS:
                del self._held[next(iter(self._held))]

    def get(self, order: str) -> dict[str, Any] | None:
        with self._lock:
            self._tidy()
            found = self._held.get(order)
        if found is None:
            return None
        return {"text": found[1].decode("utf-8", "replace"), "truncated": found[2]}


@dataclass(frozen=True)
class Result:
    status: str
    code: str | None
    exit_code: int | None
    output: bytes
    truncated: bool
    output_size: int
    output_digest: str | None


class Orders:
    """The orders of the estate (tables ``system_order``, ``system_machine_access``,
    ``system_stop``)."""

    def __init__(
        self,
        core: Core,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        outputs: Outputs | None = None,
    ) -> None:
        self._core = core
        self._store = core.store
        self._now = now
        self.key = OrderKey(core.store.path.parent / KEY_FILE)
        self.outputs = outputs or Outputs()

    # -- what a machine allows (its agent reports it) -------------------------------------

    def access(self, machine: str) -> dict[str, Any] | None:
        """The machine's policy and actions as its agent last told them; None without a runner.
        A false report gains nothing: the runner compares the digests with its own files."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT body, reported_at FROM system_machine_access WHERE machine = ?",
                (machine_name(machine),),
            ).fetchone()
        return None if row is None else {**json.loads(row[0]), "reported_at": row[1]}

    def same_access(self, machine: str, body: dict[str, Any] | None) -> bool:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT body FROM system_machine_access WHERE machine = ?", (machine,)
            ).fetchone()
        return (None if row is None else row[0]) == (None if body is None else _canonical(body))

    def save_access(self, machine: str, body: dict[str, Any] | None) -> None:
        with self._store.transaction() as conn:
            if body is None:
                conn.execute("DELETE FROM system_machine_access WHERE machine = ?", (machine,))
                return
            conn.execute(
                "INSERT INTO system_machine_access (machine, body, reported_at) VALUES (?, ?, ?)"
                " ON CONFLICT (machine) DO UPDATE SET body = excluded.body,"
                " reported_at = excluded.reported_at",
                (machine, _canonical(body), _iso(self._now())),
            )

    # -- asking ---------------------------------------------------------------------------

    def right_of(self, machine: str, action: str) -> str:
        """The MVD action that guards one of the machine's actions."""
        return RIGHTS[self._listed(machine, action)[1]["right"]]

    def _listed(self, machine: str, action: str) -> tuple[dict[str, Any], dict[str, Any]]:
        with self._store.reading() as conn:
            known = conn.execute(
                "SELECT 1 FROM system_machine WHERE name = ?", (machine_name(machine),)
            ).fetchone()
        if known is None:
            raise StateError("machine_unknown")
        access = self.access(machine)
        if access is None:
            raise StateError("machine_no_runner")
        for listed in access["actions"]:
            if listed["name"] == action:
                return access, listed
        raise StateError("order_action_unknown")

    def check(
        self, who: Principal, machine: str, action: str, parameters: dict[str, str], right: str
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        """The machine's access, the action and the role that asks, or why it cannot be asked."""
        access, listed = self._listed(machine, action)
        if RIGHTS[listed["right"]] != right:
            raise StateError("stale")  # the machine's file changed since the right was looked up
        role = self._role_for(who, right, machine)
        if role is None or who.assignment is None:
            raise StateError("order_role_only")
        allowed = access["roles"].get(role)
        if allowed is None or listed["right"] not in allowed["allow"]:
            raise StateError("order_not_allowed_there")
        if set(parameters) != set(listed["parameters"]) or not all(
            0 < len(v) <= MAX_VALUE and v.isprintable() for v in parameters.values()
        ):
            raise RouteError("order_parameters_invalid")
        return access, listed, role

    def offered(self, who: Principal, machine: str) -> list[dict[str, Any]]:
        """The machine's actions, and for each whether ``who`` may ask for it now."""
        access = self.access(machine)
        found = []
        for listed in [] if access is None else access["actions"]:
            right = RIGHTS[listed["right"]]
            role = self._role_for(who, right, machine)
            there = access["roles"].get(role) if access is not None and role is not None else None
            why = None
            if role is None:
                why = "order_role_only"
            elif there is None or listed["right"] not in there["allow"]:
                why = "order_not_allowed_there"
            mode = self._core.permissions.mode(who, right, scope(machine))
            found.append(
                {
                    "name": listed["name"],
                    "right": listed["right"],
                    "seconds": listed["seconds"],
                    "parameters": listed["parameters"],
                    "usable": why is None and mode is not None,
                    "why_not": why,
                    "needs_approval": why is None and mode is Mode.APPROVE,
                }
            )
        return found

    def ask(
        self,
        who: Principal,
        machine: str,
        action: str,
        parameters: dict[str, str],
        reason: str,
        right: str,
    ) -> dict[str, Any]:
        """Put an order in line; runs inside ``Core.perform`` under ``right``."""
        access, listed, role = self.check(who, machine, action, parameters, right)
        mode = self._core.permissions.mode(who, right, scope(machine)) or Mode.APPROVE
        order = "mo_" + secrets.token_hex(8)
        with self._store.unit() as conn:
            if self._stopped(conn):
                raise StateError("machines_stopped")
            open_orders, own = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(principal = ?), 0) FROM system_order"
                " WHERE machine = ? AND status = 'waiting'"
                " AND created_at > ?",
                (who.id, machine, _iso(self._now() - WAIT_FOR_AGENT)),
            ).fetchone()
            if open_orders >= MAX_OPEN or own >= MAX_OWN:
                raise StateError("order_queue_full")
            conn.execute(
                "INSERT INTO system_order (id, machine, status, principal, assignment, token,"
                " roles, restriction, actor, role, right, mode, reason, action, action_digest,"
                " policy_digest, parameters, seconds, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    order,
                    machine,
                    WAITING,
                    who.id,
                    who.assignment,
                    who.token,
                    json.dumps(who.roles),
                    _limits(who),
                    who.actor,
                    role,
                    right,
                    mode.value,
                    _masked_text(reason),
                    action,
                    listed["digest"],
                    access["policy"],
                    _canonical(parameters),
                    listed["seconds"],
                    _iso(self._now()),
                ),
            )
        return self._get(order)

    def _role_for(self, who: Principal, right: str, machine: str) -> str | None:
        """The role through which ``who`` holds ``right`` on this machine by name: its own role
        first, then the others it fills. A grant for every machine at once does not count, nor
        does acting for a person."""
        if who.assignment is None or who.role is None or who.via or who.standing:
            return None
        names = dict.fromkeys((who.role, *who.roles))
        return next((name for name in names if self._holds(name, right, machine)), None)

    def _holds(self, name: str, right: str, machine: str) -> bool:
        role = self._core.roles.role_by_name(name)
        return (
            role is not None
            and role.active
            and any(
                g.pattern == right and g.scope == scope(machine)
                for g in self._core.permissions.holder_grants(role.holder)
            )
        )

    # -- following ------------------------------------------------------------------------

    def _get(self, order: str) -> dict[str, Any]:
        with self._store.reading() as conn:
            row = conn.execute(SELECT + " WHERE id = ?", (order,)).fetchone()
        if row is None:
            raise StateError("order_unknown")
        return dict(zip(COLUMNS, row, strict=True))

    def own(self, who: Principal, order: str) -> dict[str, Any]:
        """An order of the entity itself, in the same assignment and with a token of the same
        reach; others, a narrower token included, learn nothing of it."""
        found = self._get(order)
        asked = (found["principal"], found["assignment"], found["restriction"])
        if asked != (who.id, who.assignment, _limits(who)):
            raise StateError("order_unknown")
        return found

    def recent(self, who: Principal, limit: int = 10) -> list[dict[str, Any]]:
        """The entity's own latest orders, for a caller that lost the answer with the id."""
        with self._store.reading() as conn:
            rows = conn.execute(
                SELECT + " WHERE principal = ? AND assignment IS ? AND restriction IS ?"
                " ORDER BY created_at DESC LIMIT ?",
                (who.id, who.assignment, _limits(who), limit),
            ).fetchall()
        return [dict(zip(COLUMNS, row, strict=True)) for row in rows]

    def shown(self, row: dict[str, Any], *, output: bool = False) -> dict[str, Any]:
        found = {name: row[name] for name in SHOWN}
        found["parameters"] = _masked(json.loads(row["parameters"]))
        if output:
            found["output"] = self.outputs.get(row["id"])
        return found

    def log(self, machine: str, before: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._store.reading() as conn:
            rows = conn.execute(
                SELECT + " WHERE machine = ? AND created_at < ? ORDER BY created_at DESC LIMIT ?",
                (machine_name(machine), before or "9999", limit),
            ).fetchall()
        return [self.shown(dict(zip(COLUMNS, row, strict=True))) for row in rows]

    # -- the last moment (the machine's agent) --------------------------------------------

    def pending(self, machine: str, *, full: bool = False) -> bool:
        """Whether a claim would bring something; changes nothing, for the long poll."""
        again = _iso(self._now() - OFFER_AGAIN)
        with self._store.reading() as conn:
            waiting, open_now, offered = conn.execute(
                "SELECT COALESCE(SUM(status = 'waiting'), 0), COUNT(*),"
                " COALESCE(SUM(status = 'running' AND taken_at IS NULL"
                " AND stop_asked_at IS NULL AND offered_at > ?), 0)"
                " FROM system_order WHERE machine = ? AND status IN ('waiting', 'running')",
                (again, machine),
            ).fetchone()
        if not open_now:
            return False
        with self._store.unit() as conn:  # the check of rights reads in steps of its own
            if self._to_stop(conn, machine):
                return True
            if full:
                return False
            return not offered and (bool(waiting) or self._untaken(conn, machine) is not None)

    def _untaken(self, conn: sqlite3.Connection, machine: str) -> dict[str, Any] | None:
        """The order the agent was given and did not confirm: perhaps it never arrived. One that
        has to stop is not offered again and holds nothing up."""
        row = conn.execute(
            SELECT + " WHERE machine = ? AND status = 'running' AND taken_at IS NULL"
            " AND stop_asked_at IS NULL AND created_at > ? ORDER BY number LIMIT 1",
            (machine, _iso(self._now() - WAIT_FOR_AGENT)),
        ).fetchone()
        return None if row is None else dict(zip(COLUMNS, row, strict=True))

    def claim(self, machine: str, *, full: bool = False) -> tuple[dict[str, Any] | None, list[int]]:
        """The next order, checked again and numbered, as the payload to sign; and the numbers
        of running orders that have to stop. One transaction, so claims never overlap.

        An order the agent does not confirm (:meth:`taken`) is offered again under the same
        number, before any other: the answer may have gone to a connection that was dead. The
        runner takes a number once, so it never runs twice. A machine that is ``full`` only
        hears what to stop; its orders wait."""
        with self._store.unit() as conn:
            now = self._now()
            stop = self._to_stop(conn, machine)
            conn.executemany(
                "UPDATE system_order SET stop_sent_at = ?,"
                " stop_asked_at = COALESCE(stop_asked_at, ?) WHERE machine = ? AND number = ?",
                [(_iso(now), _iso(now), machine, number) for number in stop],
            )
            if full:
                return None, stop
            untaken = self._untaken(conn, machine)
            if untaken is not None and datetime.fromisoformat(untaken["offered_at"]) > (
                now - OFFER_AGAIN
            ):
                return None, stop
            if untaken is not None:  # its rights still stand: ``_to_stop`` just marked the others
                return self._offer(conn, untaken, int(untaken["number"]), now), stop
            waiting = conn.execute(
                SELECT + " WHERE machine = ? AND status = 'waiting' ORDER BY created_at, rowid",
                (machine,),
            ).fetchall()
            for row in waiting:
                order = dict(zip(COLUMNS, row, strict=True))
                why = self._ended(conn, order, now)
                if why is not None:
                    self._close(conn, order, "expired" if why == "expired" else "ended", why)
                    continue
                (last,) = conn.execute(
                    "SELECT MAX(number) FROM system_order WHERE machine = ?", (machine,)
                ).fetchone()
                number = max((last or 0) + 1, int(now.timestamp() * 1000))
                return self._offer(conn, order, number, now), stop
        return None, stop

    def _offer(
        self, conn: sqlite3.Connection, order: dict[str, Any], number: int, now: datetime
    ) -> dict[str, Any]:
        machine = order["machine"]
        call = {
            "name": order["action"],
            "digest": order["action_digest"],
            "parameters": json.loads(order["parameters"]),
        }
        conn.execute(
            "UPDATE system_order SET status = 'running', number = ?, offered_at = ?,"
            " claimed_at = COALESCE(claimed_at, ?) WHERE id = ?",
            (number, _iso(now), _iso(now), order["id"]),
        )
        digest = hashlib.sha256(_canonical(call).encode("utf-8")).hexdigest()
        again = "" if order["number"] is None else " again"
        self._core.audit.append(
            order["actor"],
            order["right"],
            f"{scope(machine)} order={order['id']} number={number} call={digest} given{again}",
            "ok",
        )
        return {
            "version": 1,
            "machine": machine,
            "number": number,
            "signed_at": int(now.timestamp()),
            "role": order["role"],
            "right": order["right"].rsplit(".", 1)[1],
            "policy": order["policy_digest"],
            "action": call,
        }

    def taken(self, machine: str, number: int) -> bool:
        """The agent has the order: it is not offered again, and the log masks from now on."""
        with self._store.unit() as conn:
            order = self.numbered(machine, number)
            return self._mark_taken(conn, order)

    def _mark_taken(self, conn: sqlite3.Connection, order: dict[str, Any]) -> bool:
        return (
            conn.execute(
                "UPDATE system_order SET taken_at = ?, parameters = ?"
                " WHERE id = ? AND taken_at IS NULL",
                (
                    _iso(self._now()),
                    _canonical(_masked(json.loads(order["parameters"]))),
                    order["id"],
                ),
            ).rowcount
            > 0
        )

    def _ended(self, conn: sqlite3.Connection, order: dict[str, Any], now: datetime) -> str | None:
        """Why this order may not start (or go on); None while everything still stands."""
        if self._stopped(conn):
            return "machines_stopped"
        if (
            order["status"] == WAITING
            and datetime.fromisoformat(order["created_at"]) + WAIT_FOR_AGENT <= now
        ):
            return "expired"
        if order["token"] is not None and self._core.identities.token_revoked(order["token"]):
            return "right_ended"
        who = self._core.identities.get(order["principal"])
        if who is None or not who.active:
            return "right_ended"
        live = live_assignment(conn, order["assignment"], who.id)
        if live is None:
            return "right_ended"
        # As the entity stood when it asked: never with more roles or a wider token than then.
        then = json.loads(order["roles"])
        still = tuple(r for r in acting_roles(conn, who, live[1]) if r == live[1] or r in then)
        limit = order["restriction"]
        if limit is not None:
            patterns, limit_scope = json.loads(limit)
            who = replace(who, restriction=Restriction(tuple(patterns), limit_scope))
        who = replace(who, assignment=order["assignment"], role=live[1], roles=still)
        right, machine = order["right"], order["machine"]
        mode = self._core.permissions.mode(who, right, scope(machine))
        # The role the machine's policy will be asked about still gives this right itself.
        role = order["role"]
        if mode is None or role not in still or not self._holds(role, right, machine):
            return "right_ended"
        if mode is Mode.APPROVE and order["mode"] != Mode.APPROVE.value:
            return "needs_approval"  # the grant became stricter since
        return None

    def _to_stop(self, conn: sqlite3.Connection, machine: str) -> list[int]:
        """The numbers of running orders that were stopped or lost their right, unless the
        machine was told so a moment ago."""
        now = self._now()
        rows = conn.execute(
            SELECT + " WHERE machine = ? AND status = 'running'", (machine,)
        ).fetchall()
        found = []
        for row in rows:
            order = dict(zip(COLUMNS, row, strict=True))
            sent = order["stop_sent_at"]
            if sent is not None and datetime.fromisoformat(sent) + STOP_AGAIN > now:
                continue
            if order["stop_asked_at"] is not None or self._ended(conn, order, now) is not None:
                found.append(int(order["number"]))
        return found

    def _close(
        self, conn: sqlite3.Connection, order: dict[str, Any], status: str, code: str
    ) -> None:
        """End an order that never started; the audit chain says why."""
        conn.execute(
            "UPDATE system_order SET status = ?, code = ?, finished_at = ?, parameters = ?"
            " WHERE id = ?",
            (
                status,
                code,
                _iso(self._now()),
                _canonical(_masked(json.loads(order["parameters"]))),
                order["id"],
            ),
        )
        self._core.audit.append(
            order["actor"],
            order["right"],
            f"{scope(order['machine'])} order={order['id']} not started: {code}",
            "denied",
        )

    # -- the result -----------------------------------------------------------------------

    def numbered(self, machine: str, number: int) -> dict[str, Any]:
        with self._store.reading() as conn:
            row = conn.execute(
                SELECT + " WHERE machine = ? AND number = ?", (machine, number)
            ).fetchone()
        if row is None:
            raise StateError("order_result_invalid")
        return dict(zip(COLUMNS, row, strict=True))

    def finish(self, machine: str, number: int, result: Result) -> bool:
        """Keep how an order went, once; False when that was known already."""
        with self._store.unit() as conn:
            order = self.numbered(machine, number)
            self._mark_taken(conn, order)
            changed = conn.execute(
                "UPDATE system_order SET status = ?, code = ?, exit_code = ?, output_size = ?,"
                " output_digest = ?, finished_at = ? WHERE id = ?"
                " AND status IN ('running', 'lost')",
                (
                    result.status,
                    result.code,
                    result.exit_code,
                    result.output_size,
                    result.output_digest,
                    _iso(self._now()),
                    order["id"],
                ),
            ).rowcount
        if changed:
            self.outputs.put(order["id"], result.output, result.truncated)
        return bool(changed)

    # -- stopping -------------------------------------------------------------------------

    def stop(self, order: dict[str, Any]) -> None:
        """Stop one order: a waiting one ends here, a running one at the agent's next contact."""
        with self._store.unit() as conn:
            fresh = self._get(order["id"])
            if fresh["status"] == WAITING:
                self._close(conn, fresh, "stopped", "stop_asked")
            conn.execute(
                "UPDATE system_order SET stop_asked_at = ? WHERE id = ? AND status = 'running'"
                " AND stop_asked_at IS NULL",
                (_iso(self._now()), order["id"]),
            )

    def stopped(self) -> dict[str, Any] | None:
        with self._store.reading() as conn:
            row = conn.execute("SELECT stopped_at, stopped_by FROM system_stop").fetchone()
        return None if row is None else {"at": row[0], "by": row[1]}

    @staticmethod
    def _stopped(conn: sqlite3.Connection) -> bool:
        return conn.execute("SELECT 1 FROM system_stop").fetchone() is not None

    def stop_all(self, by: Principal) -> dict[str, int]:
        """No order starts on any machine from now on, and what runs is told to stop."""
        with self._store.unit() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO system_stop (id, stopped_at, stopped_by) VALUES (1, ?, ?)",
                (_iso(self._now()), by.actor),
            )
            waiting = conn.execute(SELECT + " WHERE status = 'waiting'").fetchall()
            for row in waiting:
                order = dict(zip(COLUMNS, row, strict=True))
                self._close(conn, order, "stopped", "machines_stopped")
            running = conn.execute(
                "UPDATE system_order SET stop_asked_at = COALESCE(stop_asked_at, ?)"
                " WHERE status = 'running'",
                (_iso(self._now()),),
            ).rowcount
        return {"waiting": len(waiting), "running": running}

    def resume(self) -> bool:
        with self._store.transaction() as conn:
            return conn.execute("DELETE FROM system_stop").rowcount > 0

    # -- the regular round (``mvd system watch``) -----------------------------------------

    def tidy(self) -> list[dict[str, Any]]:
        """End what nobody fetched, mark what never came back and forget what is over a year
        old. Returns the orders that were found lost just now."""
        lost = []
        with self._store.unit() as conn:
            now = self._now()
            for row in conn.execute(
                SELECT + " WHERE status IN ('waiting', 'running') ORDER BY created_at"
            ).fetchall():
                order = dict(zip(COLUMNS, row, strict=True))
                if order["status"] == WAITING:
                    if datetime.fromisoformat(order["created_at"]) + WAIT_FOR_AGENT <= now:
                        self._close(conn, order, "expired", "expired")
                    continue
                # An order that was never confirmed is over once it is not offered any more.
                untaken = order["taken_at"] is None
                limit = WAIT_FOR_AGENT if untaken else timedelta(seconds=order["seconds"])
                if datetime.fromisoformat(order["claimed_at"]) + limit + RESULT_GRACE <= now:
                    self._mark_taken(conn, order)
                    conn.execute(
                        "UPDATE system_order SET status = 'lost', code = ? WHERE id = ?",
                        ("not_confirmed" if untaken else None, order["id"]),
                    )
                    lost.append({k: order[k] for k in ("id", "machine", "action", "role")})
            conn.execute(
                "DELETE FROM system_order WHERE created_at < ?"
                " AND status NOT IN ('waiting', 'running')",
                (_iso(now - KEEP),),
            )
        return lost


class SharedOrders:
    """One :class:`Orders` per core: the page and the MCP tools show the same outputs, which
    live in memory only."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: tuple[Core, Orders] | None = None

    def get(self, core: Core) -> Orders:
        with self._lock:
            if self._held is None or self._held[0] is not core:
                self._held = (core, Orders(core))
            return self._held[1]
