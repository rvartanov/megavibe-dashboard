"""Removing an agent for good.

What it could do goes: its keys, connections, rights, roles, groups and how it is woken, and what
the domains hold for it (:class:`Leaving`), such as its membership of conversations. What it did
stays under its name: the audit log is not touched, and neither are messages, tasks and pages.
They refer to its row in ``principal``, so that row stays, marked ``removed_at``: in no list or
choice any more (:meth:`Identities.all`), never active again and never given anything (triggers
in the database). Its name and the display name people knew it by stay taken for the same reason:
a new agent under one of them would stand under the old one's work, and a policy of a machine that
names it would take the new one for it.

Only a paused agent goes. Never a person, an agent MVD or a machine works with, or an agent that
other active ones are a connection of.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from mvd.core.identity import Kind, Principal
from mvd.core.storage import utc_now
from mvd.core.wake import WakeNoVault

if TYPE_CHECKING:
    from mvd.core.context import Core

MANAGE = "core.principal.manage"
# Why an agent stays (``removal.refused.<code>`` in the catalogues).
UNKNOWN, PERSON, ACTIVE = "unknown", "person", "active"
CONNECTIONS, BUILTIN, MACHINE, VAULT = "connections", "builtin", "machine", "vault_needed"


class RemovalError(ValueError):
    """The agent stays; ``code`` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(f"this agent cannot be removed: {code}")
        self.code = code


def _nothing(_: str) -> dict[str, int]:
    return {}


@dataclass(frozen=True)
class Leaving:
    """What one domain holds of an agent, by principal id. ``goes`` and ``stays`` count it for
    the overview (names under ``removal.goes.`` and ``removal.stays.``), ``refuses`` gives the
    code of a reason to keep the agent, and ``clear`` takes away what goes, inside the transaction
    of the removal, with who removes it. ``last`` is for what lies outside the database and cannot
    be rolled back: it can be done again, and ``blocked`` gives the code of why it cannot be done
    now, so that this is known before anything goes. ``works_in`` is for the agent MVD itself
    works as: the assignment it works in now, None when it cannot."""

    goes: Callable[[str], Mapping[str, int]] = _nothing
    stays: Callable[[str], Mapping[str, int]] = _nothing
    refuses: Callable[[str], str | None] = lambda _: None
    blocked: Callable[[str], str | None] = lambda _: None
    clear: Callable[[str, Principal], None] = lambda _, by: None
    last: Callable[[str], None] = lambda _: None
    works_in: Callable[[str], str | None] = lambda _: None


@dataclass(frozen=True)
class Overview:
    """What goes and what stays when this agent is removed; ``refused``: why it cannot be."""

    id: str
    name: str
    display_name: str | None
    refused: str | None
    goes: dict[str, int] = field(default_factory=dict)
    stays: dict[str, int] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


# What core itself counts: rows that still give something or wait for something.
_COUNTS = {
    "keys": "SELECT COUNT(*) FROM token WHERE principal = :id AND revoked_at IS NULL"
    " AND (expires_at IS NULL OR expires_at > :now)",
    "oauth": "SELECT COUNT(*) FROM oauth_grant WHERE principal = :id AND revoked_at IS NULL"
    " AND expires_at > :now",
    "roles": "SELECT COUNT(*) FROM assignment WHERE principal = :id AND ended_at IS NULL"
    " AND (ends_at IS NULL OR ends_at > :now)",
    "rights": "SELECT COUNT(*) FROM grant_entry WHERE principal = :id",
    "groups": "SELECT COUNT(*) FROM group_member WHERE principal = :id",
    "wake": "SELECT COUNT(*) FROM wake_option WHERE principal = :id",
    "asked": "SELECT (SELECT COUNT(*) FROM approval WHERE principal = :id"
    " AND status = 'pending' AND expires_at > :now)"
    " + (SELECT COUNT(*) FROM proposal WHERE principal = :id"
    " AND status IN ('pending', 'escalated') AND expires_at > :now)",
    "connections": "SELECT COUNT(*) FROM principal WHERE connection_of = :id",
}


def _parts(core: Core) -> list[Leaving]:
    return [d.leaving(core) for d in core.domains if d.leaving is not None]


def works_in(core: Core, agent: str) -> str | None:
    """The assignment in which MVD itself works as this agent now. It needs no key for that."""
    return next((found for d in _parts(core) if (found := d.works_in(agent)) is not None), None)


def _refusal(core: Core, agent: Principal | None) -> str | None:
    if agent is None:
        return UNKNOWN
    if agent.kind is not Kind.AGENT:
        return PERSON
    # Before "active": pausing one of these is no way to remove it.
    for part in _parts(core):
        code = part.refuses(agent.id)
        if code is not None:
            return code
    if agent.active:
        return ACTIVE
    people = {p.id: p for p in core.identities.all()}
    under = (c for c, head in core.identities.connected().items() if head == agent.id)
    if any(people[c].active for c in under if c in people):
        return CONNECTIONS
    if not core.wakes.clearable(agent.id):
        return VAULT
    return next((code for p in _parts(core) if (code := p.blocked(agent.id))), None)


def overview(core: Core, agent: Principal) -> Overview:
    """What removing ``agent`` would do now; it changes nothing."""
    values = {"id": agent.id, "now": utc_now()}
    with core.store.reading() as conn:
        goes = {k: int(conn.execute(sql, values).fetchone()[0]) for k, sql in _COUNTS.items()}
    stays: dict[str, int] = {}
    for part in _parts(core):
        goes |= part.goes(agent.id)
        stays |= part.stays(agent.id)
    return Overview(
        agent.id,
        agent.name,
        core.identities.display_names().get(agent.id),
        _refusal(core, core.identities.present(agent.id)),
        {k: n for k, n in goes.items() if n},
        {k: n for k, n in stays.items() if n},
    )


def remove(core: Core, principal_id: str, by: Principal) -> Principal:
    """Remove a paused agent, all of it or nothing. The caller has checked the right
    (``core.principal.manage`` on it) and records it, in one transaction with this."""
    with core.store.unit() as conn:
        agent = core.identities.present(principal_id)
        refused = _refusal(core, agent)
        if agent is None or refused is not None:
            raise RemovalError(refused or UNKNOWN)
        parts = _parts(core)
        for part in parts:
            part.clear(agent.id, by)
        _clear(conn, agent.id, by)
        conn.execute(
            "UPDATE principal SET removed_at = ?, active = 0, connection_of = NULL,"
            " last_seen_at = NULL WHERE id = ?",
            (utc_now(), agent.id),
        )
        # What lies in the vault goes last: a refusal before this changed nothing there. And the
        # key that wakes it after all others, because only that one cannot be done again.
        for part in parts:
            part.last(agent.id)
        try:
            core.wakes.clear(agent.id)
        except WakeNoVault:
            raise RemovalError(VAULT) from None
    return agent


def _clear(conn: sqlite3.Connection, agent: str, by: Principal) -> None:
    now = utc_now()
    given = {"id": agent, "now": now, "actor": by.actor, "by": by.id}
    grants = "(SELECT id FROM oauth_grant WHERE principal = :id)"
    for sql in (
        "UPDATE token SET revoked_at = :now WHERE principal = :id AND revoked_at IS NULL",
        "UPDATE web_session SET ended_at = :now WHERE principal = :id AND ended_at IS NULL",
        "DELETE FROM signin_link WHERE principal = :id",
        "UPDATE oauth_grant SET revoked_at = COALESCE(revoked_at, :now), refresh_hash = NULL"
        " WHERE principal = :id",
        f"DELETE FROM oauth_access WHERE grant_id IN {grants}",  # noqa: S608 (constant)
        f"DELETE FROM oauth_old_refresh WHERE grant_id IN {grants}",  # noqa: S608 (constant)
        f"DELETE FROM oauth_code WHERE grant_id IN {grants}",  # noqa: S608 (constant)
        # Roles end instead of going: the record of who filled a role stays.
        "UPDATE standing_order SET ended_at = :now, ended_by = :actor WHERE ended_at IS NULL"
        " AND assignment IN (SELECT id FROM assignment WHERE principal = :id)",
        "UPDATE assignment SET ended_at = :now WHERE principal = :id AND ended_at IS NULL",
        "DELETE FROM grant_entry WHERE principal = :id",
        "DELETE FROM group_member WHERE principal = :id",
        "UPDATE principal SET connection_of = NULL WHERE connection_of = :id",
        "UPDATE approval SET status = 'rejected', decided_by = :actor, decider = :by,"
        " decided_at = :now, reason = 'agent removed'"
        " WHERE principal = :id AND status = 'pending'",
        "UPDATE proposal SET status = 'rejected', decided_by = :actor, decider = :by,"
        " decider_assignment = NULL, decided_at = :now, answer = 'agent removed'"
        " WHERE principal = :id AND status IN ('pending', 'escalated')",
    ):
        conn.execute(sql, given)
