"""The docs domain's tables: one schema, its migrations in order.

Migration 1 holds the wiki pages and their versions, migration 2 the registers with their
entries, the values and the decision log, migration 3 the proposed page changes with their
steps. Nothing in them is ever changed or deleted except a page's pointer to its current
version, a register's definition and a proposal's state.
"""

from __future__ import annotations

from mvd.core.storage import Migration, Schema

SCHEMA = Schema(
    "docs",
    (
        Migration(
            1,
            "wiki pages and their versions",
            (
                """CREATE TABLE docs_page (
                    path       TEXT PRIMARY KEY,
                    version    INTEGER NOT NULL,
                    owner      TEXT REFERENCES principal(id),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE docs_version (
                    path          TEXT NOT NULL REFERENCES docs_page(path),
                    version       INTEGER NOT NULL,
                    title         TEXT NOT NULL,
                    body          TEXT NOT NULL,
                    reason        TEXT NOT NULL DEFAULT '',
                    source        TEXT NOT NULL DEFAULT '',
                    author        TEXT NOT NULL REFERENCES principal(id),
                    actor         TEXT NOT NULL,
                    restored_from INTEGER,
                    created_at    TEXT NOT NULL,
                    PRIMARY KEY (path, version)
                ) STRICT""",
                # Versions are kept forever, and so are the pages they belong to.
                "CREATE TRIGGER docs_version_fixed BEFORE UPDATE ON docs_version"
                " BEGIN SELECT RAISE(ABORT, 'a version is never changed'); END",
                "CREATE TRIGGER docs_version_kept BEFORE DELETE ON docs_version"
                " BEGIN SELECT RAISE(ABORT, 'a version is never deleted'); END",
                "CREATE TRIGGER docs_page_kept BEFORE DELETE ON docs_page"
                " BEGIN SELECT RAISE(ABORT, 'a page is never deleted'); END",
            ),
        ),
        Migration(
            2,
            "registers, values and the decision log",
            (
                """CREATE TABLE docs_register (
                    name       TEXT PRIMARY KEY,
                    title      TEXT NOT NULL,
                    about      TEXT NOT NULL DEFAULT '',
                    fields     TEXT NOT NULL,
                    updated_by TEXT NOT NULL REFERENCES principal(id),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE docs_entry (
                    register   TEXT NOT NULL REFERENCES docs_register(name),
                    key        TEXT NOT NULL,
                    version    INTEGER NOT NULL,
                    data       TEXT NOT NULL,
                    retired    INTEGER NOT NULL DEFAULT 0,
                    reason     TEXT NOT NULL DEFAULT '',
                    author     TEXT NOT NULL REFERENCES principal(id),
                    actor      TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (register, key, version)
                ) STRICT""",
                "CREATE TRIGGER docs_entry_fixed BEFORE UPDATE ON docs_entry"
                " BEGIN SELECT RAISE(ABORT, 'a register entry is never changed'); END",
                "CREATE TRIGGER docs_entry_kept BEFORE DELETE ON docs_entry"
                " BEGIN SELECT RAISE(ABORT, 'a register entry is never deleted'); END",
                "CREATE TRIGGER docs_register_kept BEFORE DELETE ON docs_register"
                " BEGIN SELECT RAISE(ABORT, 'a register is never deleted'); END",
                # A value's every version stays; a removal is a version without a value.
                """CREATE TABLE docs_value (
                    key        TEXT NOT NULL,
                    version    INTEGER NOT NULL,
                    value      TEXT,
                    reason     TEXT NOT NULL DEFAULT '',
                    author     TEXT NOT NULL REFERENCES principal(id),
                    actor      TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (key, version)
                ) STRICT""",
                "CREATE TRIGGER docs_value_fixed BEFORE UPDATE ON docs_value"
                " BEGIN SELECT RAISE(ABORT, 'a value version is never changed'); END",
                "CREATE TRIGGER docs_value_kept BEFORE DELETE ON docs_value"
                " BEGIN SELECT RAISE(ABORT, 'a value version is never deleted'); END",
                # The decision log only grows.
                """CREATE TABLE docs_log (
                    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind       TEXT NOT NULL
                        CHECK (kind IN ('note', 'change', 'decision', 'incident')),
                    day        TEXT NOT NULL,
                    text       TEXT NOT NULL,
                    page       TEXT,
                    source     TEXT NOT NULL DEFAULT '',
                    author     TEXT NOT NULL REFERENCES principal(id),
                    actor      TEXT NOT NULL,
                    created_at TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX docs_log_author ON docs_log(author, seq)",
                "CREATE TRIGGER docs_log_fixed BEFORE UPDATE ON docs_log"
                " BEGIN SELECT RAISE(ABORT, 'the log is never changed'); END",
                "CREATE TRIGGER docs_log_kept BEFORE DELETE ON docs_log"
                " BEGIN SELECT RAISE(ABORT, 'the log is never deleted'); END",
            ),
        ),
        Migration(
            3,
            "proposed changes to pages and their review",
            (
                """CREATE TABLE docs_proposal (
                    id         TEXT PRIMARY KEY,
                    path       TEXT NOT NULL,
                    author     TEXT NOT NULL REFERENCES principal(id),
                    status     TEXT NOT NULL CHECK (status IN
                        ('open', 'changes', 'accepted', 'rejected', 'withdrawn')),
                    version    INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX docs_proposal_status ON docs_proposal(status, path)",
                # Every text, comment and decision stays; a step with a body is a revision.
                """CREATE TABLE docs_proposal_step (
                    proposal     TEXT NOT NULL REFERENCES docs_proposal(id),
                    seq          INTEGER NOT NULL,
                    kind         TEXT NOT NULL,
                    note         TEXT NOT NULL DEFAULT '',
                    body         TEXT,
                    base_version INTEGER,
                    author       TEXT NOT NULL REFERENCES principal(id),
                    actor        TEXT NOT NULL,
                    created_at   TEXT NOT NULL,
                    PRIMARY KEY (proposal, seq)
                ) STRICT""",
                "CREATE TRIGGER docs_proposal_step_fixed BEFORE UPDATE ON docs_proposal_step"
                " BEGIN SELECT RAISE(ABORT, 'a proposal step is never changed'); END",
                "CREATE TRIGGER docs_proposal_step_kept BEFORE DELETE ON docs_proposal_step"
                " BEGIN SELECT RAISE(ABORT, 'a proposal step is never deleted'); END",
                "CREATE TRIGGER docs_proposal_kept BEFORE DELETE ON docs_proposal"
                " BEGIN SELECT RAISE(ABORT, 'a proposal is never deleted'); END",
            ),
        ),
    ),
)
