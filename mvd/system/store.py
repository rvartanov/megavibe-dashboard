"""Storage on the core store: the routes with one rollback point, domains and the status.

Every table is prefixed ``system_``. The schema is a core :class:`Schema`; migrations only
add. ``system_state`` holds two slots: ``current`` (the routes that are applied) and
``previous`` (the one rollback point). Writers join an open transaction, so a change commits
together with its audit entry.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from mvd.core.storage import Migration, Schema, Store, utc_now
from mvd.system import model
from mvd.system.errors import RouteError, StateError

SCHEMA = Schema(
    "system",
    (
        Migration(
            1,
            "routes with a rollback point, domains and status",
            (
                """CREATE TABLE system_state (
                    slot     TEXT PRIMARY KEY CHECK (slot IN ('current', 'previous')),
                    revision INTEGER NOT NULL,
                    body     TEXT NOT NULL,
                    saved_at TEXT NOT NULL,
                    saved_by TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE system_domain (
                    domain TEXT PRIMARY KEY,
                    mode   TEXT NOT NULL CHECK (mode IN ('existing', 'new')),
                    status TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE system_status (
                    id            INTEGER PRIMARY KEY CHECK (id = 1),
                    last_ok       INTEGER,
                    last_at       TEXT,
                    last_error    TEXT,
                    frozen_reason TEXT
                ) STRICT""",
            ),
        ),
        Migration(
            2,
            "operation intents: what an apply is about to change outside the store",
            (
                """CREATE TABLE system_intent (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor            TEXT NOT NULL,
                    planned_revision INTEGER NOT NULL,
                    summary          TEXT NOT NULL,
                    journal          TEXT NOT NULL,
                    status           TEXT NOT NULL CHECK (
                        status IN ('pending', 'done', 'aborted', 'recovered')
                    ),
                    created_at       TEXT NOT NULL,
                    finished_at      TEXT
                ) STRICT""",
            ),
        ),
        Migration(
            3,
            "operation intents: the status abandoned",
            (
                # A CHECK constraint cannot be changed in place: rebuild the table with the new
                # list of statuses and keep every row and its id.
                """CREATE TABLE system_intent_new (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor            TEXT NOT NULL,
                    planned_revision INTEGER NOT NULL,
                    summary          TEXT NOT NULL,
                    journal          TEXT NOT NULL,
                    status           TEXT NOT NULL CHECK (
                        status IN ('pending', 'done', 'aborted', 'recovered', 'abandoned')
                    ),
                    created_at       TEXT NOT NULL,
                    finished_at      TEXT
                ) STRICT""",
                "INSERT INTO system_intent_new SELECT * FROM system_intent",
                "DROP TABLE system_intent",
                "ALTER TABLE system_intent_new RENAME TO system_intent",
            ),
        ),
        Migration(
            4,
            "machines with an agent (ADR 0006): enrolment and the last report",
            (
                """CREATE TABLE system_machine (
                    name          TEXT PRIMARY KEY,
                    principal     TEXT,
                    created_at    TEXT NOT NULL,
                    created_by    TEXT NOT NULL,
                    creator       TEXT NOT NULL,
                    code_hash     TEXT,
                    code_expires  TEXT,
                    enrolled_at   TEXT,
                    last_seen     TEXT,
                    agent_version TEXT,
                    report        TEXT,
                    reported_at   TEXT
                ) STRICT""",
            ),
        ),
        Migration(
            5,
            "routes per machine (ADR 0006 step 3): desired state with a rollback point, the "
            "revision the agent applied and the pause after a failed apply",
            (
                """CREATE TABLE system_machine_route (
                    machine  TEXT NOT NULL REFERENCES system_machine(name) ON DELETE CASCADE,
                    slot     TEXT NOT NULL CHECK (slot IN ('current', 'previous')),
                    revision INTEGER NOT NULL,
                    body     TEXT NOT NULL,
                    saved_at TEXT NOT NULL,
                    saved_by TEXT NOT NULL,
                    PRIMARY KEY (machine, slot)
                ) STRICT""",
                "ALTER TABLE system_machine ADD COLUMN applied_revision INTEGER",
                "ALTER TABLE system_machine ADD COLUMN applied_at TEXT",
                "ALTER TABLE system_machine ADD COLUMN apply_error TEXT",
                "ALTER TABLE system_machine ADD COLUMN paused_reason TEXT",
            ),
        ),
        Migration(
            6,
            "DNS records MVD manages at the provider (ADR 0006 step 5) and their revision",
            (
                """CREATE TABLE system_dns_record (
                    zone       TEXT NOT NULL,
                    name       TEXT NOT NULL,
                    type       TEXT NOT NULL,
                    content    TEXT NOT NULL,
                    ttl        INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    PRIMARY KEY (zone, name, type, content)
                ) STRICT""",
                """CREATE TABLE system_dns_state (
                    id       INTEGER PRIMARY KEY CHECK (id = 1),
                    revision INTEGER NOT NULL
                ) STRICT""",
            ),
        ),
        Migration(
            7,
            "what was seen running on each machine, to notice something new (issue 161)",
            (
                """CREATE TABLE system_machine_seen (
                    machine    TEXT NOT NULL REFERENCES system_machine(name) ON DELETE CASCADE,
                    kind       TEXT NOT NULL,
                    name       TEXT NOT NULL,
                    first_seen TEXT NOT NULL,
                    expected   INTEGER NOT NULL CHECK (expected IN (0, 1)),
                    told       INTEGER NOT NULL CHECK (told IN (0, 1)),
                    gone_at    TEXT,
                    PRIMARY KEY (machine, kind, name)
                ) STRICT""",
            ),
        ),
        Migration(
            8,
            "orders for machines (ADR 0016 step 2): what each machine allows, the orders with "
            "their outcome, and the stop on all of them",
            (
                """CREATE TABLE system_machine_access (
                    machine     TEXT PRIMARY KEY REFERENCES system_machine(name) ON DELETE CASCADE,
                    body        TEXT NOT NULL,
                    reported_at TEXT NOT NULL
                ) STRICT""",
                # No reference to the machine: the log outlives it.
                """CREATE TABLE system_order (
                    id            TEXT PRIMARY KEY,
                    machine       TEXT NOT NULL,
                    number        INTEGER,
                    status        TEXT NOT NULL,
                    code          TEXT,
                    principal     TEXT NOT NULL,
                    assignment    TEXT NOT NULL,
                    token         TEXT,
                    roles         TEXT NOT NULL,
                    restriction   TEXT,
                    actor         TEXT NOT NULL,
                    role          TEXT NOT NULL,
                    right         TEXT NOT NULL,
                    mode          TEXT NOT NULL,
                    reason        TEXT NOT NULL,
                    action        TEXT NOT NULL,
                    action_digest TEXT NOT NULL,
                    policy_digest TEXT NOT NULL,
                    parameters    TEXT NOT NULL,
                    seconds       INTEGER NOT NULL,
                    created_at    TEXT NOT NULL,
                    claimed_at    TEXT,
                    offered_at    TEXT,
                    taken_at      TEXT,
                    finished_at   TEXT,
                    stop_asked_at TEXT,
                    stop_sent_at  TEXT,
                    exit_code     INTEGER,
                    output_size   INTEGER,
                    output_digest TEXT,
                    UNIQUE (machine, number)
                ) STRICT""",
                "CREATE INDEX system_order_open ON system_order (machine, status)",
                "CREATE INDEX system_order_when ON system_order (created_at)",
                """CREATE TABLE system_stop (
                    id         INTEGER PRIMARY KEY CHECK (id = 1),
                    stopped_at TEXT NOT NULL,
                    stopped_by TEXT NOT NULL
                ) STRICT""",
            ),
        ),
        Migration(
            9,
            "sessions on machines",
            (
                """CREATE TABLE system_machine_session (
                    id          TEXT PRIMARY KEY,
                    machine     TEXT NOT NULL,
                    principal   TEXT NOT NULL,
                    assignment  TEXT NOT NULL,
                    token       TEXT,
                    roles       TEXT NOT NULL,
                    restriction TEXT,
                    actor       TEXT NOT NULL,
                    role        TEXT NOT NULL,
                    right       TEXT NOT NULL,
                    mode        TEXT NOT NULL,
                    reason      TEXT NOT NULL,
                    opened_at   TEXT NOT NULL,
                    ends_at     TEXT NOT NULL,
                    closed_at   TEXT,
                    close_code  TEXT,
                    grant_id    TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX system_machine_session_when"
                " ON system_machine_session (machine, opened_at)",
                "ALTER TABLE system_order ADD COLUMN session TEXT",
                "CREATE INDEX system_order_session ON system_order (session)",
            ),
        ),
        Migration(
            10,
            "the names in the routes a machine last applied (issue 49)",
            (
                "ALTER TABLE system_machine ADD COLUMN applied_names TEXT",
                """UPDATE system_machine SET applied_names = (
                    SELECT json_group_array(DISTINCT json_extract(item.value, '$.domain'))
                    FROM system_machine_route AS kept, json_each(kept.body) AS item
                    WHERE kept.machine = system_machine.name
                    AND kept.revision = system_machine.applied_revision
                )""",
            ),
        ),
        Migration(
            11,
            "how far a machine's journal was compared with the log of its orders (ADR 0016)",
            (
                "ALTER TABLE system_machine ADD COLUMN orders_compared_to TEXT",
                # The numbers that were told already, so a case someone closed stays closed.
                "ALTER TABLE system_machine ADD COLUMN orders_unknown TEXT NOT NULL DEFAULT '[]'",
                # Orders of before are not compared: no agent could send its journal then.
                "UPDATE system_machine SET orders_compared_to ="
                " strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')",
            ),
        ),
        Migration(
            12,
            "for whom a role gave an order (ADR 0023 step 4)",
            # Principals with the role each acts as, as JSON; NULL when the role asked by itself.
            ("ALTER TABLE system_order ADD COLUMN within TEXT",),
        ),
        Migration(
            13,
            "a machine that may be away, such as a laptop that sleeps",
            # The days without a report before it is told; 0: a machine that is always on.
            ("ALTER TABLE system_machine ADD COLUMN away_days INTEGER NOT NULL DEFAULT 0",),
        ),
        Migration(
            14,
            "whether it was told that an order never came back",
            (
                "ALTER TABLE system_order ADD COLUMN lost_told_at TEXT",
                # Those of before were told then, so a case someone closed stays closed.
                "UPDATE system_order SET lost_told_at ="
                " strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now') WHERE status = 'lost'",
            ),
        ),
        Migration(
            15,
            "what a comparison with a machine's journal found, until it was told",
            # As JSON: a list of numbers per kind. NULL when there is nothing to tell.
            ("ALTER TABLE system_machine ADD COLUMN orders_differ TEXT",),
        ),
    ),
)

PENDING = "pending"


@dataclass(frozen=True)
class Status:
    """The outcome of the last apply and whether changes are paused."""

    last_ok: bool | None = None
    last_at: str | None = None
    last_error: str | None = None
    frozen_reason: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "last_ok": self.last_ok,
            "last_at": self.last_at,
            "last_error": self.last_error,
            "frozen": self.frozen_reason is not None,
        }


def _state(row: tuple[Any, ...] | None) -> model.State | None:
    if row is None:
        return None
    routes = tuple(model.Route(**item) for item in json.loads(row[1]))
    return model.State(int(row[0]), routes)


@dataclass(frozen=True)
class Intent:
    """A change that was announced before Caddy or Tailscale were touched."""

    id: int
    actor: str
    planned_revision: int
    summary: str
    added: tuple[dict[str, Any], ...]  # Tailscale entries the apply may have made
    removed: tuple[dict[str, Any], ...]  # Tailscale entries the apply switched off


class Ledger:
    """The system tables in one core store."""

    def __init__(self, store: Store) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the system schema")
        self._store = store

    # -- routes ---------------------------------------------------------------------------

    def _slot(self, slot: str) -> model.State | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT revision, body FROM system_state WHERE slot = ?", (slot,)
            ).fetchone()
        return _state(row)

    def current(self) -> model.State:
        return self._slot("current") or model.State()

    def previous(self) -> model.State | None:
        return self._slot("previous")

    def commit(self, new: model.State, by: str) -> None:
        """Make ``new`` the current routes and keep the replaced ones as the rollback point.

        Refused when the current revision is not the one ``new`` was made from, so two
        writers never overwrite each other.
        """
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT revision, body, saved_at, saved_by FROM system_state WHERE slot = 'current'"
            ).fetchone()
            have = 0 if row is None else int(row[0])
            if have != new.revision - 1:
                raise StateError("stale")
            if row is not None:
                conn.execute(
                    "INSERT INTO system_state (slot, revision, body, saved_at, saved_by)"
                    " VALUES ('previous', ?, ?, ?, ?) ON CONFLICT (slot) DO UPDATE SET"
                    " revision = excluded.revision, body = excluded.body,"
                    " saved_at = excluded.saved_at, saved_by = excluded.saved_by",
                    tuple(row),
                )
            body = json.dumps([r.stored() for r in new.routes], sort_keys=True)
            conn.execute(
                "INSERT INTO system_state (slot, revision, body, saved_at, saved_by)"
                " VALUES ('current', ?, ?, ?, ?) ON CONFLICT (slot) DO UPDATE SET"
                " revision = excluded.revision, body = excluded.body,"
                " saved_at = excluded.saved_at, saved_by = excluded.saved_by",
                (new.revision, body, utc_now(), by),
            )

    # -- domains --------------------------------------------------------------------------

    def domains(self) -> list[dict[str, str]]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT domain, mode, status FROM system_domain ORDER BY domain"
            ).fetchall()
        return [{"domain": r[0], "mode": r[1], "status": r[2]} for r in rows]

    def save_domain(self, name: str, mode: str) -> dict[str, str]:
        name = model.host(name)
        if mode not in model.DOMAIN_MODES:
            raise RouteError("domain_mode_invalid")
        status = "existing" if mode == "existing" else "registrar_needed"
        with self._store.transaction() as conn:
            conn.execute(
                "INSERT INTO system_domain (domain, mode, status) VALUES (?, ?, ?)"
                " ON CONFLICT (domain) DO UPDATE SET mode = excluded.mode,"
                " status = excluded.status",
                (name, mode, status),
            )
        return {"domain": name, "mode": mode, "status": status}

    def remove_domain(self, name: str) -> None:
        name = model.host(name)
        used = any(r.domain == name for r in self.current().routes)
        with self._store.transaction() as conn:
            if used:
                raise RouteError("domain_in_use")
            if conn.execute("DELETE FROM system_domain WHERE domain = ?", (name,)).rowcount == 0:
                raise RouteError("domain_unknown")

    # -- operation intents ----------------------------------------------------------------

    def begin_intent(self, actor: str, planned_revision: int, summary: str) -> int:
        """Record that an apply is about to change the outside world; joins an open transaction."""
        with self._store.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO system_intent (actor, planned_revision, summary, journal, status,"
                " created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
                (
                    actor,
                    planned_revision,
                    summary,
                    json.dumps({"added": [], "removed": []}),
                    utc_now(),
                ),
            )
            return int(cursor.lastrowid or 0)

    def save_journal(
        self, intent: int, added: list[dict[str, Any]], removed: list[dict[str, Any]]
    ) -> None:
        body = json.dumps({"added": added, "removed": removed}, sort_keys=True)
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE system_intent SET journal = ? WHERE id = ? AND status = 'pending'",
                (body, intent),
            )

    def finish_intent(self, intent: int, status: str) -> None:
        """Close an intent (``done``, ``aborted``, ``recovered`` or ``abandoned``); joins an open
        transaction. Only a pending intent changes."""
        if status not in ("done", "aborted", "recovered", "abandoned"):
            raise ValueError(status)
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE system_intent SET status = ?, finished_at = ?"
                " WHERE id = ? AND status = 'pending'",
                (status, utc_now(), intent),
            )

    def pending_intents(self) -> list[Intent]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, actor, planned_revision, summary, journal FROM system_intent"
                " WHERE status = 'pending' ORDER BY id"
            ).fetchall()
        found: list[Intent] = []
        for row in rows:
            journal = json.loads(row[4])
            found.append(
                Intent(
                    int(row[0]),
                    row[1],
                    int(row[2]),
                    row[3],
                    tuple(journal.get("added", [])),
                    tuple(journal.get("removed", [])),
                )
            )
        return found

    # -- status ---------------------------------------------------------------------------

    def status(self) -> Status:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT last_ok, last_at, last_error, frozen_reason FROM system_status WHERE id = 1"
            ).fetchone()
        if row is None:
            return Status()
        return Status(None if row[0] is None else bool(row[0]), row[1], row[2], row[3])

    def record_apply(self, ok: bool, error: str | None = None) -> None:
        with self._store.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO system_status (id) VALUES (1)")
            conn.execute(
                "UPDATE system_status SET last_ok = ?, last_at = ?, last_error = ? WHERE id = 1",
                (int(ok), utc_now(), error),
            )

    def set_frozen(self, reason: str | None) -> None:
        with self._store.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO system_status (id) VALUES (1)")
            conn.execute("UPDATE system_status SET frozen_reason = ? WHERE id = 1", (reason,))
