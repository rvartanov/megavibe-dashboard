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
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from mvd.core import choices
from mvd.core.approvals import MASK, SECRET_KEY
from mvd.core.context import Core
from mvd.core.identity import Principal, Restriction, acting_roles, live_assignment
from mvd.core.oidc import KeyFileError, read_or_make_wrap_key
from mvd.core.permissions import Mode
from mvd.system import actions
from mvd.system.errors import RouteError, StateError
from mvd.system.machines import MACHINE, SCOPE_PREFIX, machine_name, scope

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
# Not ``sk-`` inside a word (a name such as ``desk-a``); the start of a JWT and of an AWS key in
# capitals only, as they always are.
SECRET_VALUE = re.compile(
    r"(?i:mvd_|gh[a-z]_|github_pat_|(?<![a-z0-9])sk-|xox[a-z]-|BEGIN )|eyJ|AKIA"
)

# What a command may hold is up to 16 KB of anybody's making: every pattern here takes a time
# that grows with the length only (a test holds it to that).
_VALUE = r"""(?:"[^"]*"?|'[^']*'?|[^\s"';|&)]+)"""
_WORD = re.compile(r"[\w-]+")
_TELLING = re.compile(r"(?i)pass|secret|token|key|credential|pwd")
_ASSIGNED = re.compile(rf"([\"']?\s*[=:]\s*){_VALUE}")
_NEXT = re.compile(rf"(\s+){_VALUE}")
_PEM = re.compile(r"-----BEGIN [^\n]*(?:\n(?![ \t]*-----END )[^\n]*)*(?:\n[ \t]*-----END [^\n]*)?")
_PARTS = (
    re.compile(r"((?i:bearer|basic)\s+)[^\s\"']+"),
    re.compile(r"(://[^\s/:@]*:)[^\s/@]+(?=@)"),
    re.compile(rf"(\bsshpass\s+-p\s*){_VALUE}"),
    re.compile(r"(\b(?:mysql|mariadb)[\w-]{0,20}\s(?:[^\n;|&]{0,200}?\s)?-p)[^\s;|&]+"),
    re.compile(r"((?<!\S)-u\s*[\"']?[^\s:\"']{1,100}:)[^\s\"']+"),
)

Limits = dict[tuple[str, str], int | None]  # commands at once, per machine and role
COLUMNS = (
    "id", "machine", "number", "status", "code", "principal", "assignment", "token",
    "roles",
    "restriction", "actor", "role", "right", "mode", "reason", "action", "action_digest",
    "policy_digest", "parameters", "seconds", "created_at", "claimed_at", "offered_at",
    "taken_at", "finished_at", "stop_asked_at", "stop_sent_at", "exit_code", "output_size",
    "output_digest", "session", "within",
)  # fmt: skip
COMPARE_EDGE = timedelta(minutes=2)  # an order of this moment may not be in the journal yet
COMPARE_WITHIN = timedelta(days=2)  # the machine compares every day
MAX_TOLD = 5  # numbers named in a case
SELECT = f"SELECT {', '.join(COLUMNS)} FROM system_order"  # noqa: S608 (fixed column names)
# What the log and the entity see: not the ids behind the actor, nor the inner bookkeeping.
SHOWN = (
    "id", "machine", "number", "status", "code", "actor", "role", "right", "mode", "reason",
    "action", "seconds", "created_at", "claimed_at", "finished_at", "stop_asked_at", "exit_code",
    "output_size", "output_digest", "session",
)  # fmt: skip
SESSION_COLUMNS = (
    "id", "machine", "principal", "assignment", "token", "roles", "restriction", "actor", "role",
    "right", "mode", "reason", "opened_at", "ends_at", "closed_at", "close_code",
    "grant_id",
)  # fmt: skip
SESSION_SELECT = (
    f"SELECT {', '.join(SESSION_COLUMNS)}"  # noqa: S608 (fixed column names)
    " FROM system_machine_session"
)


def iso(when: datetime) -> str:
    return when.isoformat(timespec="microseconds")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _masked(order: dict[str, Any]) -> dict[str, str]:
    """The parameters of an order as the log keeps them."""
    parameters: dict[str, str] = json.loads(order["parameters"])
    if order["session"] is not None:
        return {"command": masked_command(parameters["command"])}
    return {
        name: MASK if SECRET_KEY.search(name) or SECRET_VALUE.search(value) else value
        for name, value in parameters.items()
    }


def masked_command(text: str) -> str:
    """A command without what looks like a secret: ``NAME=value`` and ``--name value`` with a
    telling name, a sign-in header, a password in an address, and values of a known form. A
    help and no promise: secrets do not belong in commands (ADR 0016 decision 14)."""
    text = _named(_PEM.sub(MASK, text))
    for pattern in _PARTS:
        text = pattern.sub(lambda m: m[1] + MASK, text)
    return re.sub(r"\S+", lambda m: MASK if SECRET_VALUE.search(m[0]) else m[0], text)


def _named(text: str) -> str:
    """The value after each telling name covered."""
    parts, done = [], 0
    for word in _WORD.finditer(text):
        if word.start() < done or not _TELLING.search(word[0]):
            continue
        value = _ASSIGNED.match(text, word.end())
        if value is None and word[0].startswith("-"):
            value = _NEXT.match(text, word.end())
        if value is not None:
            parts += [text[done : value.end(1)], MASK]
            done = value.end()
    return "".join([*parts, text[done:]])


def masked_text(text: str) -> str:
    return " ".join(MASK if SECRET_VALUE.search(word) else word for word in text.split(" "))


def limits(who: Principal) -> str | None:
    limit = who.restriction
    return None if limit is None else json.dumps([limit.patterns, limit.scope])


def behind(who: Principal) -> str | None:
    """For whom a role asks, within whose rights the order stays: ids with the role of each."""
    found = []
    one = who.within
    while one is not None:
        found.append((one.id, one.role))
        one = one.within
    return json.dumps(found[::-1]) if found else None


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


class Compared(NamedTuple):
    """The numbers that differ between a machine's journal and the log, each told once."""

    unknown: list[int]  # ran there, and not in this log (or as refused)
    missing: list[int]  # done according to this log, and not in the journal
    unchecked: list[int]  # done, and from before what the journal still has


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
        self.now = now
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
                (machine, _canonical(body), iso(self.now())),
            )

    # -- asking ---------------------------------------------------------------------------

    def right_of(self, machine: str, action: str) -> str:
        """The MVD action that guards one of the machine's actions."""
        return RIGHTS[self._listed(machine, action)[1]["right"]]

    def runner_access(self, machine: str) -> dict[str, Any]:
        """What the machine allows, or why it takes no orders."""
        with self._store.reading() as conn:
            known = conn.execute(
                "SELECT 1 FROM system_machine WHERE name = ?", (machine_name(machine),)
            ).fetchone()
        if known is None:
            raise StateError("machine_unknown")
        access = self.access(machine)
        if access is None:
            raise StateError("machine_no_runner")
        return access

    def _listed(self, machine: str, action: str) -> tuple[dict[str, Any], dict[str, Any]]:
        access = self.runner_access(machine)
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
        role = self.role_for(who, right, machine)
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
            role = self.role_for(who, right, machine)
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
            if self.is_stopped(conn):
                raise StateError("machines_stopped")
            self._room(conn, who, machine)
            conn.execute(
                "INSERT INTO system_order (id, machine, status, principal, assignment, token,"
                " roles, restriction, actor, role, right, mode, reason, action, action_digest,"
                " policy_digest, parameters, seconds, created_at, within)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    order,
                    machine,
                    WAITING,
                    who.id,
                    who.assignment,
                    who.token,
                    self.roles_of(who),
                    limits(who),
                    who.actor,
                    role,
                    right,
                    mode.value,
                    masked_text(reason),
                    action,
                    listed["digest"],
                    access["policy"],
                    _canonical(parameters),
                    listed["seconds"],
                    iso(self.now()),
                    behind(who),
                ),
            )
        return self._get(order)

    def _room(self, conn: sqlite3.Connection, who: Principal, machine: str) -> None:
        open_orders, own = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(principal = ?), 0) FROM system_order"
            " WHERE machine = ? AND status = 'waiting' AND created_at > ?",
            (who.id, machine, iso(self.now() - WAIT_FOR_AGENT)),
        ).fetchone()
        if open_orders >= MAX_OPEN or own >= MAX_OWN:
            raise StateError("order_queue_full")

    @staticmethod
    def roles_of(who: Principal) -> str:
        return json.dumps(who.roles)

    def add_command(
        self,
        conn: sqlite3.Connection,
        who: Principal,
        session: dict[str, Any],
        command: str,
        seconds: int,
        policy: str,
    ) -> str:
        """Put a command of an open session in line, with the session's role, right and mode."""
        self._room(conn, who, session["machine"])
        order = "mo_" + secrets.token_hex(8)
        conn.execute(
            "INSERT INTO system_order (id, machine, status, principal, assignment, token, roles,"
            " restriction, actor, role, right, mode, reason, action, action_digest,"
            " policy_digest, parameters, seconds, created_at, session)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                order,
                session["machine"],
                WAITING,
                who.id,
                who.assignment,
                who.token,
                self.roles_of(who),
                limits(who),
                who.actor,
                session["role"],
                session["right"],
                session["mode"],
                session["reason"],
                "command",
                "",
                policy,
                _canonical({"command": command}),
                seconds,
                iso(self.now()),
                session["id"],
            ),
        )
        return order

    def session_ended(
        self, conn: sqlite3.Connection, session: dict[str, Any], now: datetime
    ) -> str | None:
        """Why this session is over; None while it and everything behind it still stand. What
        is over is closed for good, at the latest by the regular round (``tidy``): a right or an
        entity that comes back later does not bring it back."""
        if session["closed_at"] is not None:
            return str(session["close_code"])
        if datetime.fromisoformat(session["ends_at"]) <= now:
            return "session_over"
        why = self._ended(conn, {**session, "status": RUNNING, "session": None}, now)
        if why is not None:
            conn.execute(
                "UPDATE system_machine_session SET closed_at = ?, close_code = ?"
                " WHERE id = ? AND closed_at IS NULL",
                (iso(now), why, session["id"]),
            )
        return why

    def role_for(self, who: Principal, right: str, machine: str) -> str | None:
        """The role through which ``who`` holds ``right`` on this machine by name: its own role
        first, then the others it fills. A grant for every machine at once does not count, nor
        does acting for a person."""
        if who.assignment is None or who.role is None or who.via or who.standing:
            return None
        names = dict.fromkeys((who.role, *who.roles))
        return next((name for name in names if self._holds(name, right, machine)), None)

    def _holds(self, name: str, right: str, machine: str) -> bool:
        return bool(self.grants_of(name, right, machine))

    def grants_of(self, name: str, right: str, machine: str) -> list[str]:
        """The grants that give a role ``right`` on this machine by name."""
        role = self._core.roles.role_by_name(name)
        if role is None or not role.active:
            return []
        return [
            g.id
            for g in self._core.permissions.holder_grants(role.holder)
            if g.pattern == right and g.scope == scope(machine)
        ]

    def really(self, who: Principal, right: str, on: str | None) -> bool:
        """Whether ``who`` can use ``right`` on a scope: through a role, on a machine by name, and
        when that machine's own policy lets the role."""
        machine = (on or "").removeprefix(SCOPE_PREFIX)
        if on != scope(machine) or not MACHINE.fullmatch(machine):
            return False
        role = self.role_for(who, right, machine)
        access = self.access(machine) if role else None
        there = access["roles"].get(role) if access else None
        return there is not None and actions.ORDER_RIGHTS[right] in there["allow"]

    # -- following ------------------------------------------------------------------------

    def _get(self, order: str) -> dict[str, Any]:
        with self._store.reading() as conn:
            row = conn.execute(SELECT + " WHERE id = ?", (order,)).fetchone()
        if row is None:
            raise StateError("order_unknown")
        return dict(zip(COLUMNS, row, strict=True))

    def own(self, who: Principal, order: str) -> dict[str, Any]:
        """An order of the entity itself, in the same assignment and with a token of the same
        reach, for the same person; others, a narrower token included, learn nothing of it."""
        found = self._get(order)
        asked = (found["principal"], found["assignment"], found["restriction"], found["within"])
        if asked != (who.id, who.assignment, limits(who), behind(who)):
            raise StateError("order_unknown")
        return found

    def recent(self, who: Principal, limit: int = 10) -> list[dict[str, Any]]:
        """The entity's own latest orders, for a caller that lost the answer with the id."""
        with self._store.reading() as conn:
            rows = conn.execute(
                SELECT + " WHERE principal = ? AND assignment IS ? AND restriction IS ?"
                " AND within IS ? ORDER BY created_at DESC LIMIT ?",
                (who.id, who.assignment, limits(who), behind(who), limit),
            ).fetchall()
        return [dict(zip(COLUMNS, row, strict=True)) for row in rows]

    def shown(self, row: dict[str, Any], *, output: bool = False) -> dict[str, Any]:
        found = {name: row[name] for name in SHOWN}
        # Covered in the table itself once the order went to the machine or ended.
        raw = row["taken_at"] is None and row["finished_at"] is None
        found["parameters"] = _masked(row) if raw else json.loads(row["parameters"])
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
        again = iso(self.now() - OFFER_AGAIN)
        with self._store.reading() as conn:
            open_now, offered = conn.execute(
                "SELECT COUNT(*),"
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
            return not offered and (
                self._untaken(conn, machine) is not None
                or next(self._waiting(conn, machine, self.now(), {}), None) is not None
            )

    def _at_once(self, machine: str, role: str) -> int | None:
        """How many commands one agent with this role may have running on the machine, which then
        has a folder for each agent; None when it does not tell them apart."""
        access = self.access(machine)
        there = None if access is None else access["roles"].get(role)
        return None if there is None else there.get("at_once")

    @staticmethod
    def _running(conn: sqlite3.Connection, order: dict[str, Any]) -> int:
        """How many commands the agent of this order has running there with this role."""
        (number,) = conn.execute(
            "SELECT COUNT(*) FROM system_order WHERE machine = ? AND principal = ? AND role = ?"
            " AND status = 'running' AND session IS NOT NULL AND right = ?",
            (order["machine"], order["principal"], order["role"], actions.MACHINE_SSH),
        ).fetchone()
        return int(number)

    def _held(self, conn: sqlite3.Connection, order: dict[str, Any], most: Limits) -> bool:
        """Whether the agent has as many commands running as the machine lets it, so that this
        one waits for its turn. ``most`` keeps the limits for one round."""
        if order["session"] is None or order["right"] != actions.MACHINE_SSH:
            return False
        there = (order["machine"], order["role"])
        if there not in most:
            most[there] = self._at_once(*there)
        limit = most[there]
        return limit is not None and self._running(conn, order) >= limit

    def _expire(self, conn: sqlite3.Connection, order: dict[str, Any], most: Limits) -> None:
        """Close what waited too long: for the machine, or for the agent's own other commands."""
        code = "agent_busy" if self._held(conn, order, most) else "expired"
        self._close(conn, order, "expired", code)

    def _waiting(
        self,
        conn: sqlite3.Connection,
        machine: str,
        now: datetime,
        most: Limits,
    ) -> Iterator[dict[str, Any]]:
        """What waits, the oldest first, without the commands of an agent that has as many
        running as the machine lets it: those wait for their turn, and others go first. One that
        ended while it waited does come along, so that it is closed."""
        for row in conn.execute(
            SELECT + " WHERE machine = ? AND status = 'waiting' ORDER BY created_at, rowid",
            (machine,),
        ).fetchall():
            order = dict(zip(COLUMNS, row, strict=True))
            if self._held(conn, order, most) and self._ended(conn, order, now) is None:
                continue
            yield order

    def _untaken(self, conn: sqlite3.Connection, machine: str) -> dict[str, Any] | None:
        """The order the agent was given and did not confirm: perhaps it never arrived. One that
        has to stop is not offered again and holds nothing up."""
        row = conn.execute(
            SELECT + " WHERE machine = ? AND status = 'running' AND taken_at IS NULL"
            " AND stop_asked_at IS NULL AND created_at > ? ORDER BY number LIMIT 1",
            (machine, iso(self.now() - WAIT_FOR_AGENT)),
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
            now = self.now()
            stop = self._to_stop(conn, machine)
            conn.executemany(
                "UPDATE system_order SET stop_sent_at = ?,"
                " stop_asked_at = COALESCE(stop_asked_at, ?) WHERE machine = ? AND number = ?",
                [(iso(now), iso(now), machine, number) for number in stop],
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
            most: Limits = {}
            for order in self._waiting(conn, machine, now, most):
                why = self._ended(conn, order, now)
                if why == "expired":
                    self._expire(conn, order, most)
                    continue
                if why is not None:
                    self._close(conn, order, "ended", why)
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
        kind, call = self._call(conn, order)
        conn.execute(
            "UPDATE system_order SET status = 'running', number = ?, offered_at = ?,"
            " claimed_at = COALESCE(claimed_at, ?) WHERE id = ?",
            (number, iso(now), iso(now), order["id"]),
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
            kind: call,
        }

    def _call(self, conn: sqlite3.Connection, order: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """What the machine is asked: an action from its list, or a command in a session."""
        parameters = json.loads(order["parameters"])
        if order["session"] is None:
            return "action", {
                "name": order["action"],
                "digest": order["action_digest"],
                "parameters": parameters,
            }
        opened, ends = conn.execute(
            "SELECT opened_at, ends_at FROM system_machine_session WHERE id = ?",
            (order["session"],),
        ).fetchone()
        # The id and not the name: that can change, and another may get it later.
        own_folder = (
            order["right"] == actions.MACHINE_SSH
            and self._at_once(order["machine"], order["role"]) is not None
        )
        return "session", {
            "id": order["session"],
            "opened_at": int(datetime.fromisoformat(opened).timestamp()),
            "ends_at": int(datetime.fromisoformat(ends).timestamp()),
            "command": parameters["command"],
            "seconds": order["seconds"],
        } | ({"agent": order["principal"]} if own_folder else {})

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
                    iso(self.now()),
                    _canonical(_masked(order)),
                    order["id"],
                ),
            ).rowcount
            > 0
        )

    def _ended(self, conn: sqlite3.Connection, order: dict[str, Any], now: datetime) -> str | None:
        """Why this order may not start (or go on); None while everything still stands."""
        if self.is_stopped(conn):
            return "machines_stopped"
        if (
            order["status"] == WAITING
            and datetime.fromisoformat(order["created_at"]) + WAIT_FOR_AGENT <= now
        ):
            return "expired"
        # A session stands on the very grant it was opened with: given again is not the same one.
        grant = order.get("grant_id")
        if order["session"] is not None:
            row = conn.execute(SESSION_SELECT + " WHERE id = ?", (order["session"],)).fetchone()
            session = dict(zip(SESSION_COLUMNS, row, strict=True))
            if session["closed_at"] is not None:
                return "session_closed"
            if datetime.fromisoformat(session["ends_at"]) <= now:
                return "session_over"
            grant = session["grant_id"]
        if order["token"] is not None and self._core.way_in_revoked(order["token"]):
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
        # Its single rights count along: one that got stricter since stops it (the role itself
        # still has to give the right, below).
        who = replace(who, assignment=order["assignment"], role=live[1], roles=still, adds=True)
        if order.get("within") is not None:
            for_whom = self._core.all_of(json.loads(order["within"]))
            if for_whom is None:
                return "right_ended"
            who = replace(who, within=for_whom)
        # What a person chose for the connection it came in with, as it is now.
        if order["token"] is not None:
            who = replace(who, chosen=choices.narrowed(conn, order["token"]))
        right, machine = order["right"], order["machine"]
        mode = self._core.permissions.mode(who, right, scope(machine))
        # The role the machine's policy will be asked about still gives this right itself.
        role = order["role"]
        grants = self.grants_of(role, right, machine)
        if mode is None or role not in still or not grants:
            return "right_ended"
        if grant is not None and grant not in grants:
            return "right_ended"
        if mode is Mode.APPROVE and order["mode"] != Mode.APPROVE.value:
            return "needs_approval"  # the grant became stricter since
        return None

    def _to_stop(self, conn: sqlite3.Connection, machine: str) -> list[int]:
        """The numbers of running orders that were stopped or lost their right, unless the
        machine was told so a moment ago."""
        now = self.now()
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
                iso(self.now()),
                _canonical(_masked(order)),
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
                    iso(self.now()),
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
                (iso(self.now()), order["id"]),
            )

    def stopped(self) -> dict[str, Any] | None:
        with self._store.reading() as conn:
            row = conn.execute("SELECT stopped_at, stopped_by FROM system_stop").fetchone()
        return None if row is None else {"at": row[0], "by": row[1]}

    @staticmethod
    def is_stopped(conn: sqlite3.Connection) -> bool:
        return conn.execute("SELECT 1 FROM system_stop").fetchone() is not None

    def stop_all(self, by: Principal) -> dict[str, int]:
        """No order starts on any machine from now on, and what runs is told to stop."""
        with self._store.unit() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO system_stop (id, stopped_at, stopped_by) VALUES (1, ?, ?)",
                (iso(self.now()), by.actor),
            )
            waiting = conn.execute(SELECT + " WHERE status = 'waiting'").fetchall()
            for row in waiting:
                order = dict(zip(COLUMNS, row, strict=True))
                self._close(conn, order, "stopped", "machines_stopped")
            conn.execute(
                "UPDATE system_machine_session SET closed_at = ?, close_code = 'machines_stopped'"
                " WHERE closed_at IS NULL AND ends_at > ?",
                (iso(self.now()), iso(self.now())),
            )
            running = conn.execute(
                "UPDATE system_order SET stop_asked_at = COALESCE(stop_asked_at, ?)"
                " WHERE status = 'running'",
                (iso(self.now()),),
            ).rowcount
        return {"waiting": len(waiting), "running": running}

    def resume(self) -> bool:
        with self._store.transaction() as conn:
            return conn.execute("DELETE FROM system_stop").rowcount > 0

    # -- the regular round (``mvd system watch``) -----------------------------------------

    # -- the journal of the machine --------------------------------------------------------

    def compare(self, machine: str, since: datetime, until: datetime, ran: list[int]) -> Compared:
        """The orders that ran between two moments, by the machine's own journal, against this
        log. Every order is looked at once: from where the last comparison ended, also when the
        journal does not go back that far (any more)."""
        there = set(ran)
        with self._store.transaction() as conn:
            before, told, untold = conn.execute(
                "SELECT orders_compared_to, orders_unknown, orders_differ FROM system_machine"
                " WHERE name = ?",
                (machine,),
            ).fetchone()
            first = since if before is None else datetime.fromisoformat(before) - COMPARE_EDGE
            rows = conn.execute(
                "SELECT number, status, claimed_at FROM system_order"
                " WHERE machine = ? AND number IS NOT NULL",
                (machine,),
            ).fetchall()
            # A refused order did not run; when it did after all, that is as strange.
            unknown = there - {int(row[0]) for row in rows if row[1] != "refused"}
            done = {
                int(row[0]): datetime.fromisoformat(row[2])
                for row in rows
                if row[1] in ("done", "timeout") and int(row[0]) not in there
            }
            missing = [
                n for n, at in done.items() if max(first, since) < at <= until - COMPARE_EDGE
            ]
            unchecked = [n for n, at in done.items() if first < at <= since]
            # What still runs is looked at next time.
            running = [datetime.fromisoformat(row[2]) for row in rows if row[1] == RUNNING]
            reached = min([until, *running])
            found = Compared(
                sorted(unknown - set(json.loads(told))), sorted(missing), sorted(unchecked)
            )
            differ = json.loads(untold or "{}")
            for kind, numbers in found._asdict().items():
                differ[kind] = sorted({*differ.get(kind, []), *numbers})
            conn.execute(
                "UPDATE system_machine SET orders_compared_to = ?, orders_unknown = ?,"
                " orders_differ = ? WHERE name = ?",
                (
                    max(iso(reached), before or ""),
                    json.dumps(sorted(unknown)),
                    json.dumps(differ) if any(differ.values()) else None,
                    machine,
                ),
            )
        return found

    def tell_differences(self, core: Core, actor: str) -> int:
        """Publish what the comparisons found and nobody was told yet, one event per machine.
        Kept until everyone who listens took it, so nothing in between loses it."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT name, orders_differ FROM system_machine WHERE orders_differ IS NOT NULL"
                " ORDER BY name"
            ).fetchall()
        done = 0
        for machine, kept in rows:
            found = json.loads(kept)
            some = sorted(n for numbers in found.values() for n in numbers)[:MAX_TOLD]
            told = {
                "machine": machine,
                "numbers": ", ".join(map(str, some)),
                **{kind: len(numbers) for kind, numbers in found.items()},
            }
            if core.events.publish("system.orders.differ", actor, told).failed:
                continue
            done += 1
            with self._store.unit() as conn:
                conn.execute(
                    "UPDATE system_machine SET orders_differ = NULL"
                    " WHERE name = ? AND orders_differ = ?",
                    (machine, kept),
                )
        return done

    def not_compared(self) -> list[str]:
        """Machines where orders ran, without a comparison for two days."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT m.name FROM system_machine m WHERE"
                " COALESCE(m.orders_compared_to, '') < ?1 AND EXISTS (SELECT 1 FROM system_order o"
                " WHERE o.machine = m.name AND o.status IN ('done', 'timeout')"
                " AND o.claimed_at < ?1 AND o.claimed_at > COALESCE(m.orders_compared_to, ''))"
                " ORDER BY m.name",
                (iso(self.now() - COMPARE_WITHIN),),
            ).fetchall()
        return [str(row[0]) for row in rows]

    def lost_untold(self) -> list[dict[str, Any]]:
        """The orders that never came back and of which nobody was told yet. Kept in the
        database: the watch may stop between the mark and the notice."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, machine, action, role FROM system_order"
                " WHERE status = 'lost' AND lost_told_at IS NULL ORDER BY created_at"
            ).fetchall()
        return [dict(zip(("id", "machine", "action", "role"), row, strict=True)) for row in rows]

    def lost_told(self, order: str) -> None:
        with self._store.unit() as conn:
            conn.execute(
                "UPDATE system_order SET lost_told_at = ? WHERE id = ?", (iso(self.now()), order)
            )

    def tidy(self) -> None:
        """End what nobody fetched, mark what never came back (see :meth:`lost_untold`) and
        forget what is over a year old."""
        most: Limits = {}
        with self._store.unit() as conn:
            now = self.now()
            for row in conn.execute(
                SELECT + " WHERE status IN ('waiting', 'running') ORDER BY created_at"
            ).fetchall():
                order = dict(zip(COLUMNS, row, strict=True))
                if order["status"] == WAITING:
                    if datetime.fromisoformat(order["created_at"]) + WAIT_FOR_AGENT <= now:
                        self._expire(conn, order, most)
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
            conn.execute(
                "DELETE FROM system_order WHERE created_at < ?"
                " AND status NOT IN ('waiting', 'running')"
                " AND NOT (status = 'lost' AND lost_told_at IS NULL)",
                (iso(now - KEEP),),
            )
            for row in conn.execute(
                SESSION_SELECT + " WHERE closed_at IS NULL AND ends_at > ?", (iso(now),)
            ).fetchall():
                self.session_ended(conn, dict(zip(SESSION_COLUMNS, row, strict=True)), now)
            conn.execute(
                "DELETE FROM system_machine_session WHERE opened_at < ? AND NOT EXISTS"
                " (SELECT 1 FROM system_order o WHERE o.session = system_machine_session.id)",
                (iso(now - KEEP),),
            )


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

    def may(self, core: Core, who: Principal, right: str, on: str | None) -> bool:
        return self.get(core).really(who, right, on)
