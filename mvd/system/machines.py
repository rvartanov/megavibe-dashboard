"""Machines with an agent (ADR 0006): enrolment, the agent's token and its last report.

A person with the risky ``system.machine.manage`` grant creates a machine and gets a one-time
enrolment code. ``mvd-agent enrol`` on that machine trades the code for a token of the
machine's own principal (``machine.<name>``), which holds only the agent actions, scoped to
``machine:<name>``. With it the agent polls and reports what the machine's own Caddy serves;
it cannot read other machines or any other domain. A new code for an enrolled machine revokes
the agent's tokens when it is used, so a lost or replaced machine is cut off. The agent
principal records the person who made the machine as its creator, so the separation of duties
in core applies (a creator never hands roles to their own creations). A removed machine's
name stays taken: its principal is never handed out again.

Only the hash of a code is stored. A wrong, used and expired code all give the same answer.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.core.context import Core
from mvd.core.given import Way, giving
from mvd.core.identity import IdentityError, Kind, Principal, Restriction
from mvd.core.machine_checks import PRINCIPAL_PREFIX
from mvd.core.storage import utc_now
from mvd.system import certificates, take_over
from mvd.system.actions import AGENT_POLL, AGENT_REPORT
from mvd.system.errors import RouteError, StateError
from mvd.system.inventory import own_orders, without_states

MACHINE = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")
CODE_MINUTES = 15
AGENT_TOKEN_DAYS = 365
SCOPE_PREFIX = "machine:"


def machine_name(value: object) -> str:
    if not isinstance(value, str) or not MACHINE.fullmatch(value):
        raise RouteError("machine_name_invalid")
    return value


def principal_name(machine: str) -> str:
    return PRINCIPAL_PREFIX + machine


def scope(machine: str) -> str:
    return SCOPE_PREFIX + machine


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


# A machine heard of within this time is not back from a silence.
JUST_NOW = timedelta(minutes=3)


def _just_now(last_seen: object) -> bool:
    return last_seen is not None and _now() - datetime.fromisoformat(str(last_seen)) < JUST_NOW


_COLUMNS: tuple[str, ...] = (
    "name",
    "principal",
    "created_at",
    "created_by",
    "code_expires",
    "enrolled_at",
    "last_seen",
    "agent_version",
    "paused_reason",
    "reported_at",
    "away_days",
)


_SELECT = (
    "SELECT name, principal, created_at, created_by, code_expires, enrolled_at, last_seen,"
    " agent_version, paused_reason, reported_at, away_days, report FROM system_machine"
)


class Machines:
    """The machines of the estate on the core store (table ``system_machine``)."""

    def __init__(self, core: Core) -> None:
        self._core = core
        self._store = core.store

    # -- reading ------------------------------------------------------------------------

    def all(self) -> list[dict[str, Any]]:
        with self._store.reading() as conn:
            rows = conn.execute(_SELECT + " ORDER BY name").fetchall()
        return [self._summary(row) for row in rows]

    def get(self, name: str) -> dict[str, Any]:
        with self._store.reading() as conn:
            row = conn.execute(
                _SELECT + " WHERE name = ?",
                (machine_name(name),),
            ).fetchone()
            if row is None:
                raise StateError("machine_unknown")
            report = json.loads(row[-1]) if row[-1] else None
            take_over.mark(conn, str(row[0]), report)
        found = self._summary(row)
        found["report"] = report
        # With the state of each, as on the list of all certificates.
        found["certificates"] = certificates.soonest_first(
            certificates.of_report(found["name"], report or {}, _now())
        )
        return found

    def set_away(self, name: str, days: int) -> None:
        """How many days the machine may stay away before that is told; 0: always on."""
        with self._store.transaction() as conn:
            done = conn.execute(
                "UPDATE system_machine SET away_days = ? WHERE name = ?",
                (days, machine_name(name)),
            )
            if done.rowcount != 1:
                raise StateError("machine_unknown")

    def _summary(self, row: tuple[Any, ...]) -> dict[str, Any]:
        found = dict(zip(_COLUMNS, row[:-1], strict=True))
        found.pop("principal")
        # Why is on the machine's routes, for whoever may read those.
        found["paused"] = found.pop("paused_reason") is not None
        found["code_pending"] = found.pop("code_expires") is not None
        found["enrolled"] = found["enrolled_at"] is not None
        report = json.loads(row[-1]) if row[-1] else None
        found["counts"] = None if report is None else counts(report)
        sites = ((report or {}).get("caddy") or {}).get("sites") or []
        found["unmanaged"] = sum(not s.get("managed") for s in sites)
        ends = [
            c["expires"]
            for c in certificates.soonest_first(
                certificates.of_report(found["name"], report or {}, _now())
            )
        ]
        found["next_expiry"] = ends[0] if ends else None
        return found

    def by_principal(self, principal_id: str) -> str | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT name FROM system_machine WHERE principal = ?", (principal_id,)
            ).fetchone()
        return None if row is None else str(row[0])

    # -- managing (system.machine.manage) -------------------------------------------------

    def create(self, name: str, by: Principal) -> dict[str, str]:
        """A new machine and its first enrolment code (returned once)."""
        name = machine_name(name)
        code = secrets.token_urlsafe(24)
        expires = (_now() + timedelta(minutes=CODE_MINUTES)).isoformat(timespec="seconds")
        with self._store.unit() as conn:
            taken = conn.execute("SELECT 1 FROM system_machine WHERE name = ?", (name,)).fetchone()
            # A principal with the agent's name (an earlier, removed machine or anything else)
            # is never taken over.
            if taken or self._core.identities.by_name(principal_name(name)) is not None:
                raise StateError("machine_exists")
            conn.execute(
                "INSERT INTO system_machine (name, created_at, created_by, creator, code_hash,"
                " code_expires) VALUES (?, ?, ?, ?, ?, ?)",
                (name, utc_now(), by.actor, by.id, _hash(code), expires),
            )
        return {"machine": name, "code": code, "expires": expires}

    def new_code(self, name: str) -> dict[str, str]:
        """A fresh enrolment code; an older unused code stops working."""
        name = machine_name(name)
        code = secrets.token_urlsafe(24)
        expires = (_now() + timedelta(minutes=CODE_MINUTES)).isoformat(timespec="seconds")
        with self._store.transaction() as conn:
            changed = conn.execute(
                "UPDATE system_machine SET code_hash = ?, code_expires = ? WHERE name = ?",
                (_hash(code), expires, name),
            ).rowcount
        if not changed:
            raise StateError("machine_unknown")
        return {"machine": name, "code": code, "expires": expires}

    def remove(self, name: str) -> None:
        """Forget the machine; its agent principal is switched off and its tokens revoked.
        The name stays taken."""
        name = machine_name(name)
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT principal FROM system_machine WHERE name = ?", (name,)
            ).fetchone()
            if row is None:
                raise StateError("machine_unknown")
            if row[0] is not None:
                self._cut_off(str(row[0]))
                self._core.identities.set_active(str(row[0]), False)
            conn.execute("DELETE FROM system_machine_route WHERE machine = ?", (name,))
            conn.execute("DELETE FROM system_machine_seen WHERE machine = ?", (name,))
            conn.execute("DELETE FROM system_machine WHERE name = ?", (name,))

    def _cut_off(self, principal_id: str) -> int:
        revoked = 0
        for token in self._core.identities.tokens(principal_id):
            if token["revoked_at"] is None and self._core.identities.revoke_token(str(token["id"])):
                revoked += 1
        return revoked

    # -- the agent ------------------------------------------------------------------------

    def enrol(self, name: object, code: object, version: str) -> tuple[str, str, int]:
        """Trade a valid code for a new agent token: ``(machine, token, revoked)``.

        The code is used up in the same transaction. The machine's principal and its scoped
        grant are made on first enrolment; a later one revokes the earlier tokens.
        """
        if not isinstance(name, str) or not MACHINE.fullmatch(name):
            raise StateError("enrol_code_invalid")
        if not isinstance(code, str) or not 8 <= len(code) <= 128:
            raise StateError("enrol_code_invalid")
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT principal, code_hash, code_expires, creator FROM system_machine"
                " WHERE name = ?",
                (name,),
            ).fetchone()
            valid = (
                row is not None
                and row[1] is not None
                and row[2] is not None
                and hmac.compare_digest(str(row[1]), _hash(code))
                and datetime.fromisoformat(str(row[2])) > _now()
            )
            if not valid:
                raise StateError("enrol_code_invalid")
            principal_id = row[0]
            revoked = 0
            if principal_id is None:
                principal_id = self._principal(name, str(row[3]))
            else:
                revoked = self._cut_off(str(principal_id))
            # The token is restricted to the two agent actions on this machine, whatever
            # else the principal may have been given since.
            _, token = self._core.identities.issue_token(
                str(principal_id),
                f"agent {name}",
                days=AGENT_TOKEN_DAYS,
                restriction=Restriction((AGENT_POLL, AGENT_REPORT), scope(name)),
            )
            now = utc_now()
            conn.execute(
                "UPDATE system_machine SET principal = ?, code_hash = NULL, code_expires = NULL,"
                " enrolled_at = ?, last_seen = ?, agent_version = ? WHERE name = ?",
                (principal_id, now, now, version, name),
            )
        return name, token, revoked

    def _principal(self, name: str, creator: str) -> str:
        """The agent principal of a machine enrolling for the first time, with the person who
        made the machine as its creator and only the two agent actions, scoped to it."""
        try:
            principal = self._core.identities.add(
                principal_name(name), Kind.AGENT, created_by=creator, machine=True
            )
        except IdentityError:
            raise StateError("machine_exists") from None
        with giving(Way.MVD):
            for action in (AGENT_POLL, AGENT_REPORT):
                self._core.permissions.grant(
                    principal, by=principal, pattern=action, scope=scope(name), bootstrap=True
                )
        return principal.id

    def seen(self, name: str, version: str | None) -> None:
        """A sign of life. Quiet while it says nothing new, so open pages read nothing again."""
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT last_seen, agent_version FROM system_machine WHERE name = ?", (name,)
            ).fetchone()
            news = row is None or not _just_now(row[0]) or version not in (None, row[1])
            with self._store.transaction() if news else self._store.quiet():
                conn.execute(
                    "UPDATE system_machine SET last_seen = ?,"
                    " agent_version = COALESCE(?, agent_version) WHERE name = ?",
                    (utc_now(), version, name),
                )

    def unchanged(self, name: str, report: dict[str, Any]) -> bool:
        """Whether nothing changed but the state of a service or container, which is not worth
        an audit entry."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT report FROM system_machine WHERE name = ?", (name,)
            ).fetchone()
            if row is None or row[0] is None:
                return False
            before, after = (
                without_states(each, lambda services: own_orders(conn, name, services))
                for each in (json.loads(row[0]), report)
            )
        return _canonical(before) == _canonical(after)

    def only_alive(self, name: str, report: dict[str, Any]) -> bool:
        """Whether this report tells nothing at all: the same as the last one, from a machine
        that was heard of just now. Then an open page has nothing to read again."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT report, last_seen FROM system_machine WHERE name = ?", (name,)
            ).fetchone()
        return row is not None and row[0] == _canonical(report) and _just_now(row[1])

    def report(self, name: str, report: dict[str, Any]) -> bool:
        """Keep the agent's report; True when it differs from the one kept before."""
        body = _canonical(report)
        now = utc_now()
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT report FROM system_machine WHERE name = ?", (name,)
            ).fetchone()
            if row is None:
                raise StateError("machine_unknown")
            changed = row[0] != body
            conn.execute(
                "UPDATE system_machine SET report = ?, reported_at = ?, last_seen = ?,"
                " agent_version = ? WHERE name = ?",
                (body, now, now, report["version"], name),
            )
        return bool(changed)


def _canonical(report: dict[str, Any]) -> str:
    return json.dumps(report, sort_keys=True, separators=(",", ":"))


def counts(report: dict[str, Any]) -> dict[str, int]:
    """How much the report holds, for lists and audit entries (no host names)."""
    caddy = report.get("caddy") or {}
    return {
        "sites": len(caddy.get("sites") or []),
        "listeners": len(report.get("listeners") or []),
        "certificates": len(report.get("certificates") or []),
        "tailscale": len(report.get("tailscale") or []),
    }
