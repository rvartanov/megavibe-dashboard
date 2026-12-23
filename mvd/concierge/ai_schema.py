"""The tables of the AI that answers as the Concierge (ADR 0023); see :mod:`mvd.concierge.ai`."""

from __future__ import annotations

from mvd.core.storage import Migration

MIGRATIONS = (
    Migration(
        5,
        "the AI that answers as the Concierge: its work, its costs and the emergency stop",
        (
            """CREATE TABLE concierge_ai_job (
            id         INTEGER PRIMARY KEY,
            thread     TEXT NOT NULL REFERENCES concierge_thread(id),
            seq        INTEGER NOT NULL,
            model      TEXT NOT NULL,
            started_at TEXT NOT NULL,
            busy_until TEXT NOT NULL,
            ended_at   TEXT,
            outcome    TEXT,
            UNIQUE (thread, seq)
        ) STRICT""",
            "CREATE INDEX concierge_ai_job_started ON concierge_ai_job (started_at)",
            # One row per request to the provider; ``settled`` 0: the most it can have cost.
            """CREATE TABLE concierge_ai_cost (
            id            INTEGER PRIMARY KEY,
            job           INTEGER NOT NULL REFERENCES concierge_ai_job(id),
            at            TEXT NOT NULL,
            millionths    INTEGER NOT NULL CHECK (millionths >= 0),
            settled       INTEGER NOT NULL DEFAULT 0 CHECK (settled IN (0, 1)),
            input_tokens  INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0
        ) STRICT""",
            "CREATE INDEX concierge_ai_cost_at ON concierge_ai_cost (at)",
            """CREATE TABLE concierge_ai_stop (
            id         INTEGER PRIMARY KEY CHECK (id = 1),
            stopped_at TEXT NOT NULL
        ) STRICT""",
            # Written by the person in their own browser session (see ``threads.Message.own``).
            "ALTER TABLE concierge_message ADD COLUMN own INTEGER NOT NULL DEFAULT 0"
            " CHECK (own IN (0, 1))",
            "UPDATE concierge_message SET own = instruction",
        ),
    ),
    Migration(
        6,
        "what the AI of the Concierge changed and still has to tell the person",
        (
            """CREATE TABLE concierge_ai_change (
            id   INTEGER PRIMARY KEY,
            job  INTEGER NOT NULL REFERENCES concierge_ai_job(id),
            line TEXT NOT NULL,
            done INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1))
        ) STRICT""",
        ),
    ),
    Migration(
        7,
        "calls of the AI of the Concierge that wait for a person's approval",
        (
            # ``arguments``: the exact call, as the approval was asked for; empty once it ended.
            """CREATE TABLE concierge_ai_waiting (
            id        INTEGER PRIMARY KEY,
            job       INTEGER NOT NULL REFERENCES concierge_ai_job(id),
            approval  TEXT NOT NULL UNIQUE,
            person    TEXT NOT NULL REFERENCES principal(id),
            tool      TEXT NOT NULL,
            arguments TEXT NOT NULL,
            line      TEXT NOT NULL,
            state     TEXT NOT NULL DEFAULT 'waits'
                      CHECK (state IN ('waits', 'rejected', 'expired', 'late', 'failed')),
            told      INTEGER NOT NULL DEFAULT 0 CHECK (told IN (0, 1))
        ) STRICT""",
        ),
    ),
)
