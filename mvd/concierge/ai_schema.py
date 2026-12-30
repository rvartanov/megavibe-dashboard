"""The tables of the AI that answers as the Concierge (ADR 0023); see :mod:`mvd.concierge.ai`."""

from __future__ import annotations

from mvd.core.storage import Migration

# The tables that point at the jobs are made anew with it, with what they hold. Never change this:
# it is part of migrations that ran.
_KEPT = (
    """CREATE TABLE concierge_ai_cost_new (
        id            INTEGER PRIMARY KEY,
        job           INTEGER NOT NULL REFERENCES concierge_ai_job_new(id),
        at            TEXT NOT NULL,
        millionths    INTEGER NOT NULL CHECK (millionths >= 0),
        settled       INTEGER NOT NULL DEFAULT 0 CHECK (settled IN (0, 1)),
        input_tokens  INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0
    ) STRICT""",
    "INSERT INTO concierge_ai_cost_new SELECT id, job, at, millionths, settled,"
    " input_tokens, output_tokens FROM concierge_ai_cost",
    """CREATE TABLE concierge_ai_change_new (
        id   INTEGER PRIMARY KEY,
        job  INTEGER NOT NULL REFERENCES concierge_ai_job_new(id),
        line TEXT NOT NULL,
        done INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1))
    ) STRICT""",
    "INSERT INTO concierge_ai_change_new SELECT id, job, line, done FROM concierge_ai_change",
    """CREATE TABLE concierge_ai_waiting_new (
        id        INTEGER PRIMARY KEY,
        job       INTEGER NOT NULL REFERENCES concierge_ai_job_new(id),
        approval  TEXT NOT NULL UNIQUE,
        person    TEXT NOT NULL REFERENCES principal(id),
        tool      TEXT NOT NULL,
        arguments TEXT NOT NULL,
        line      TEXT NOT NULL,
        state     TEXT NOT NULL DEFAULT 'waits'
                  CHECK (state IN ('waits', 'rejected', 'expired', 'late', 'failed')),
        told      INTEGER NOT NULL DEFAULT 0 CHECK (told IN (0, 1))
    ) STRICT""",
    "INSERT INTO concierge_ai_waiting_new SELECT id, job, approval, person, tool,"
    " arguments, line, state, told FROM concierge_ai_waiting",
    "DROP TABLE concierge_ai_waiting",
    "DROP TABLE concierge_ai_change",
    "DROP TABLE concierge_ai_cost",
    "DROP TABLE concierge_ai_job",
    "ALTER TABLE concierge_ai_job_new RENAME TO concierge_ai_job",
    "ALTER TABLE concierge_ai_cost_new RENAME TO concierge_ai_cost",
    "ALTER TABLE concierge_ai_change_new RENAME TO concierge_ai_change",
    "ALTER TABLE concierge_ai_waiting_new RENAME TO concierge_ai_waiting",
    "CREATE INDEX concierge_ai_job_started ON concierge_ai_job (started_at)",
    "CREATE INDEX concierge_ai_job_case ON concierge_ai_job (case_id)",
    "CREATE INDEX concierge_ai_cost_at ON concierge_ai_cost (at)",
)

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
    Migration(
        8,
        "the AI of the Concierge also works on cases, without a person's message",
        (
            # Work belongs to a message or to a case. SQLite cannot take NOT NULL off a column, so
            # the table and those that point at it are made anew: the ones that point first go.
            """CREATE TABLE concierge_ai_job_new (
            id         INTEGER PRIMARY KEY,
            thread     TEXT REFERENCES concierge_thread(id),
            case_id    TEXT REFERENCES concierge_case(id),
            seq        INTEGER NOT NULL,
            model      TEXT NOT NULL,
            started_at TEXT NOT NULL,
            busy_until TEXT NOT NULL,
            ended_at   TEXT,
            outcome    TEXT,
            UNIQUE (thread, seq),
            CHECK ((thread IS NULL) != (case_id IS NULL))
        ) STRICT""",
            "INSERT INTO concierge_ai_job_new (id, thread, seq, model, started_at, busy_until,"
            " ended_at, outcome) SELECT id, thread, seq, model, started_at, busy_until, ended_at,"
            " outcome FROM concierge_ai_job",
            *_KEPT,
        ),
    ),
    Migration(
        9,
        "the AI of the Concierge also works on its own tasks",
        (
            """CREATE TABLE concierge_ai_job_new (
            id         INTEGER PRIMARY KEY,
            thread     TEXT REFERENCES concierge_thread(id),
            case_id    TEXT REFERENCES concierge_case(id),
            task       TEXT,
            seq        INTEGER NOT NULL,
            model      TEXT NOT NULL,
            started_at TEXT NOT NULL,
            busy_until TEXT NOT NULL,
            ended_at   TEXT,
            outcome    TEXT,
            UNIQUE (thread, seq),
            CHECK ((thread IS NOT NULL) + (case_id IS NOT NULL) + (task IS NOT NULL) = 1)
        ) STRICT""",
            "INSERT INTO concierge_ai_job_new (id, thread, case_id, seq, model, started_at,"
            " busy_until, ended_at, outcome) SELECT id, thread, case_id, seq, model, started_at,"
            " busy_until, ended_at, outcome FROM concierge_ai_job",
            *_KEPT,
            "CREATE INDEX concierge_ai_job_task ON concierge_ai_job (task)",
        ),
    ),
    Migration(
        10,
        "the role and the agent of the Concierge come with MVD",
        (
            # What the role was given once: a right somebody takes away stays away.
            """CREATE TABLE concierge_ai_given (
            name TEXT PRIMARY KEY
        ) STRICT""",
            # The agent MVD works as, once an AI was chosen.
            """CREATE TABLE concierge_ai_self (
            one   INTEGER PRIMARY KEY CHECK (one = 1),
            agent TEXT NOT NULL REFERENCES principal(id)
        ) STRICT""",
        ),
    ),
    Migration(
        11,
        "whether the provider takes the key",
        (
            # ``about``: which key and model were asked; ``code`` is empty when both are fine.
            """CREATE TABLE concierge_ai_key (
            one        INTEGER PRIMARY KEY CHECK (one = 1),
            about      TEXT NOT NULL,
            code       TEXT NOT NULL,
            checked_at TEXT NOT NULL
        ) STRICT""",
        ),
    ),
    Migration(
        12,
        "which model gave an answer",
        (
            # ``made_by``: provider/model; ``moved``: the one that could not, and the code why.
            "ALTER TABLE concierge_message ADD COLUMN made_by TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE concierge_message ADD COLUMN moved TEXT NOT NULL DEFAULT ''",
        ),
    ),
    Migration(
        13,
        "the language of the page a thread was written on",
        ("ALTER TABLE concierge_thread ADD COLUMN language TEXT NOT NULL DEFAULT ''",),
    ),
)
