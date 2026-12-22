-- The hub database schema at version 18: the hub's own migrations 1 to 18 in order,
-- copied from its store, for tests only (synthetic data, no hub code).
-- migration 1
CREATE TABLE participant (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    kind       TEXT NOT NULL CHECK (kind IN ('human', 'agent')),
    role       TEXT NOT NULL CHECK (role IN ('member', 'admin', 'trusted')),
    active     INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE domain (
    name       TEXT PRIMARY KEY CHECK (name GLOB '[a-z]*' AND length(name) <= 40),
    created_at TEXT NOT NULL
);

CREATE TABLE domain_access (
    domain      TEXT NOT NULL REFERENCES domain(name),
    participant TEXT NOT NULL REFERENCES participant(id),
    layer       INTEGER NOT NULL CHECK (layer BETWEEN 1 AND 3),
    granted_by  TEXT NOT NULL,
    granted_at  TEXT NOT NULL,
    PRIMARY KEY (domain, participant)
);

CREATE TABLE token (
    id          TEXT PRIMARY KEY,
    participant TEXT NOT NULL REFERENCES participant(id),
    hash        TEXT NOT NULL UNIQUE,
    label       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT,
    revoked_at  TEXT
);

CREATE TABLE conversation (
    id         TEXT PRIMARY KEY,
    domain     TEXT NOT NULL REFERENCES domain(name),
    visibility TEXT NOT NULL CHECK (visibility IN ('public', 'circle', 'private')),
    title      TEXT NOT NULL,
    created_by TEXT NOT NULL REFERENCES participant(id),
    created_at TEXT NOT NULL
);

CREATE TABLE conversation_member (
    conversation TEXT NOT NULL REFERENCES conversation(id),
    participant  TEXT NOT NULL REFERENCES participant(id),
    added_by     TEXT NOT NULL,
    added_at     TEXT NOT NULL,
    PRIMARY KEY (conversation, participant)
);

CREATE TABLE message (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    id           TEXT NOT NULL UNIQUE,
    conversation TEXT NOT NULL REFERENCES conversation(id),
    sender       TEXT NOT NULL REFERENCES participant(id),
    sender_layer INTEGER NOT NULL,
    sender_role  TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('normal', 'question', 'task')),
    text         TEXT NOT NULL,
    reply_to     TEXT REFERENCES message(id),
    assignee     TEXT REFERENCES participant(id),
    status       TEXT CHECK (status IN ('open', 'accepted', 'done', 'refused')),
    created_at   TEXT NOT NULL
);
CREATE INDEX message_by_conversation ON message (conversation, seq);
CREATE INDEX message_by_sender ON message (sender, created_at);

-- Append-only: who did what, never message text or token values.
CREATE TABLE audit (
    seq     INTEGER PRIMARY KEY AUTOINCREMENT,
    time    TEXT NOT NULL,
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    target  TEXT NOT NULL,
    detail  TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;

-- Messages are kept forever: no deletes.
CREATE TRIGGER message_no_delete BEFORE DELETE ON message
BEGIN SELECT RAISE(ABORT, 'messages are kept'); END;
-- Only a task's status may change; everything else is fixed once written.
CREATE TRIGGER message_fixed BEFORE UPDATE OF
    id, conversation, sender, sender_layer, sender_role, kind, text, reply_to, assignee,
    created_at ON message
BEGIN SELECT RAISE(ABORT, 'messages are fixed'); END;
-- migration 2
-- Browser sessions: the cookie holds a random id, the table only its hash.
CREATE TABLE web_session (
    hash        TEXT PRIMARY KEY,
    participant TEXT NOT NULL REFERENCES participant(id),
    token       TEXT NOT NULL REFERENCES token(id),
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    ended_at    TEXT
);
-- migration 3
ALTER TABLE message ADD COLUMN mentions TEXT NOT NULL DEFAULT '[]';
DROP TRIGGER message_fixed;
CREATE TRIGGER message_fixed BEFORE UPDATE OF
    id, conversation, sender, sender_layer, sender_role, kind, text, reply_to, assignee,
    created_at, mentions ON message
BEGIN SELECT RAISE(ABORT, 'messages are fixed'); END;

-- How and for what a participant wants to be woken.
CREATE TABLE wake_pref (
    participant    TEXT PRIMARY KEY REFERENCES participant(id),
    scope          TEXT NOT NULL DEFAULT 'direct' CHECK (scope IN ('direct', 'all')),
    batch_seconds  INTEGER NOT NULL DEFAULT 0 CHECK (batch_seconds BETWEEN 0 AND 3600),
    webhook_url    TEXT,
    webhook_secret TEXT,
    webhook_cursor INTEGER NOT NULL DEFAULT 0,
    webhook_due    TEXT,
    webhook_fails  INTEGER NOT NULL DEFAULT 0,
    updated_at     TEXT NOT NULL
);

-- Up to where a participant has seen its inbox.
CREATE TABLE inbox_seen (
    participant TEXT PRIMARY KEY REFERENCES participant(id),
    seq         INTEGER NOT NULL
);
-- migration 4
-- OAuth: a token may hang on the token that approved it (revoke one, end both).
ALTER TABLE token ADD COLUMN parent TEXT REFERENCES token(id);

CREATE TABLE oauth_client (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    redirect_uris TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE oauth_code (
    hash         TEXT PRIMARY KEY,
    client       TEXT NOT NULL REFERENCES oauth_client(id),
    participant  TEXT NOT NULL REFERENCES participant(id),
    parent       TEXT NOT NULL REFERENCES token(id),
    redirect_uri TEXT NOT NULL,
    challenge    TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    used_at      TEXT
);

CREATE TABLE oauth_refresh (
    hash        TEXT PRIMARY KEY,
    client      TEXT NOT NULL REFERENCES oauth_client(id),
    participant TEXT NOT NULL REFERENCES participant(id),
    parent      TEXT NOT NULL REFERENCES token(id),
    family      TEXT NOT NULL,
    access      TEXT NOT NULL REFERENCES token(id),
    expires_at  TEXT NOT NULL,
    used_at     TEXT
);
CREATE INDEX oauth_refresh_family ON oauth_refresh(family);
CREATE INDEX token_parent ON token(parent);
-- migration 5
CREATE TABLE profile (
    participant TEXT PRIMARY KEY REFERENCES participant(id),
    about       TEXT NOT NULL DEFAULT '',
    contact     TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL,
    updated_by  TEXT NOT NULL REFERENCES participant(id)
);
ALTER TABLE audit ADD COLUMN token TEXT;
-- migration 6
-- Handbook: pages with versions that are kept forever.
CREATE TABLE hb_page (
    path       TEXT PRIMARY KEY,
    version    INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE hb_version (
    path          TEXT NOT NULL REFERENCES hb_page(path),
    version       INTEGER NOT NULL,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    reason        TEXT NOT NULL,
    author        TEXT NOT NULL REFERENCES participant(id),
    token         TEXT,
    restored_from INTEGER,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (path, version)
);
CREATE TRIGGER hb_version_fixed BEFORE UPDATE ON hb_version
BEGIN SELECT RAISE(ABORT, 'handbook versions are kept forever'); END;
CREATE TRIGGER hb_version_kept BEFORE DELETE ON hb_version
BEGIN SELECT RAISE(ABORT, 'handbook versions are kept forever'); END;
CREATE TRIGGER hb_page_kept BEFORE DELETE ON hb_page
BEGIN SELECT RAISE(ABORT, 'handbook pages are kept forever'); END;
CREATE VIRTUAL TABLE hb_search USING fts5(
    path UNINDEXED, title, body, tokenize = 'unicode61 remove_diacritics 2'
);
-- migration 7
-- Handbook log: what each participant did or decided. Kept forever.
CREATE TABLE hb_log (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    author     TEXT NOT NULL REFERENCES participant(id),
    token      TEXT,
    kind       TEXT NOT NULL CHECK (kind IN ('note', 'change', 'decision', 'incident')),
    text       TEXT NOT NULL,
    page       TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX hb_log_author ON hb_log(author, seq);
CREATE TRIGGER hb_log_fixed BEFORE UPDATE ON hb_log
BEGIN SELECT RAISE(ABORT, 'the log is kept forever'); END;
CREATE TRIGGER hb_log_kept BEFORE DELETE ON hb_log
BEGIN SELECT RAISE(ABORT, 'the log is kept forever'); END;
-- migration 8
-- Handbook rights: each page has a class and an owner; changes can be proposed.
ALTER TABLE hb_page ADD COLUMN class TEXT NOT NULL DEFAULT 'shared'
    CHECK (class IN ('own', 'domain', 'shared', 'rules'));
ALTER TABLE hb_page ADD COLUMN owner TEXT REFERENCES participant(id);
ALTER TABLE hb_page ADD COLUMN domain TEXT;
CREATE TABLE hb_proposal (
    id           TEXT PRIMARY KEY,
    path         TEXT NOT NULL,
    base_version INTEGER NOT NULL,
    body         TEXT NOT NULL,
    reason       TEXT NOT NULL,
    author       TEXT NOT NULL REFERENCES participant(id),
    token        TEXT,
    status       TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'accepted', 'rejected', 'withdrawn')),
    decided_by   TEXT REFERENCES participant(id),
    decided_at   TEXT,
    note         TEXT,
    version      INTEGER,
    created_at   TEXT NOT NULL
);
CREATE INDEX hb_proposal_open ON hb_proposal(status, path);
CREATE TRIGGER hb_proposal_kept BEFORE DELETE ON hb_proposal
BEGIN SELECT RAISE(ABORT, 'proposals are kept forever'); END;
CREATE TRIGGER hb_proposal_fixed BEFORE UPDATE OF
    id, path, base_version, body, reason, author, token, created_at ON hb_proposal
BEGIN SELECT RAISE(ABORT, 'a proposal text is fixed'); END;
-- migration 9
-- Registers: typed lists (components, access, roles, repos, waiting).
-- A register is a name and a list of fields; entries keep every version.
CREATE TABLE hb_register (
    name       TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    about      TEXT NOT NULL DEFAULT '',
    fields     TEXT NOT NULL,
    class      TEXT NOT NULL DEFAULT 'shared'
        CHECK (class IN ('own', 'domain', 'shared', 'rules')),
    owner      TEXT REFERENCES participant(id),
    domain     TEXT,
    updated_by TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE hb_entry (
    register   TEXT NOT NULL REFERENCES hb_register(name),
    key        TEXT NOT NULL,
    version    INTEGER NOT NULL,
    data       TEXT NOT NULL,
    retired    INTEGER NOT NULL DEFAULT 0,
    reason     TEXT NOT NULL,
    author     TEXT NOT NULL REFERENCES participant(id),
    token      TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (register, key, version)
);
CREATE TRIGGER hb_entry_fixed BEFORE UPDATE ON hb_entry
BEGIN SELECT RAISE(ABORT, 'register entries are kept forever'); END;
CREATE TRIGGER hb_entry_kept BEFORE DELETE ON hb_entry
BEGIN SELECT RAISE(ABORT, 'register entries are kept forever'); END;
CREATE TRIGGER hb_register_kept BEFORE DELETE ON hb_register
BEGIN SELECT RAISE(ABORT, 'registers are kept forever'); END;
CREATE VIEW hb_entry_now AS
SELECT e.* FROM hb_entry e
WHERE e.version = (SELECT max(version) FROM hb_entry x
                   WHERE x.register = e.register AND x.key = e.key);
-- migration 10
-- Handbook values: the real text behind {{placeholders}} (host names and the
-- like, never secrets). Only admin and trusted read them; the rendered copy
-- for agent accounts fills them in.
CREATE TABLE hb_value (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- migration 11
-- Wake routes: each participant chooses how it is woken (one or more routes).
-- A route to a new address waits for a trusted participant's approval.
-- Secrets are never read back through the API.
CREATE TABLE wake_route (
    id            TEXT PRIMARY KEY,
    participant   TEXT NOT NULL REFERENCES participant(id),
    kind          TEXT NOT NULL CHECK (kind IN
                  ('webhook', 'claude-routine', 'openclaw', 'hermes', 'push')),
    url           TEXT NOT NULL,
    label         TEXT NOT NULL DEFAULT '',
    scope         TEXT NOT NULL DEFAULT 'direct' CHECK (scope IN ('direct', 'all')),
    batch_seconds INTEGER NOT NULL DEFAULT 0 CHECK (batch_seconds BETWEEN 0 AND 3600),
    quiet         INTEGER NOT NULL DEFAULT 1,
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'active', 'paused')),
    secret        TEXT,
    cursor        INTEGER NOT NULL DEFAULT 0,
    due           TEXT,
    fails         INTEGER NOT NULL DEFAULT 0,
    last_ok       TEXT,
    last_error    TEXT,
    approved_by   TEXT,
    created_by    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX wake_route_participant ON wake_route (participant);
-- The one webhook a trusted participant set before becomes a route.
INSERT INTO wake_route (id, participant, kind, url, label, scope, batch_seconds, quiet,
    status, secret, cursor, due, fails, approved_by, created_by, created_at, updated_at)
SELECT 'wr_' || lower(hex(randomblob(8))), participant, 'webhook', webhook_url, 'webhook',
    scope, batch_seconds, 0,
    CASE WHEN webhook_fails >= 10 THEN 'paused' ELSE 'active' END,
    webhook_secret, webhook_cursor, webhook_due, webhook_fails, 'migration', 'migration',
    updated_at, updated_at
FROM wake_pref WHERE webhook_url IS NOT NULL;
UPDATE wake_pref SET webhook_url = NULL, webhook_secret = NULL;
-- migration 12
-- Read markers per conversation (the web page marks a conversation read when it
-- is opened) and items set aside with "Later" on the overview.
CREATE TABLE conv_read (
    participant  TEXT NOT NULL REFERENCES participant(id),
    conversation TEXT NOT NULL REFERENCES conversation(id),
    seq          INTEGER NOT NULL,
    PRIMARY KEY (participant, conversation)
);
-- Everything that exists now counts as read, so nobody starts with a backlog.
INSERT INTO conv_read (participant, conversation, seq)
SELECT p.id, c.id, (SELECT coalesce(max(seq), 0) FROM message) FROM participant p, conversation c;
CREATE TABLE attention_later (
    participant TEXT NOT NULL REFERENCES participant(id),
    item        TEXT NOT NULL,
    until       TEXT NOT NULL,
    PRIMARY KEY (participant, item)
);
-- migration 13
-- "Later" never hides anything for good: remember when an item was first set
-- aside, so the overview can show it again after a week.
ALTER TABLE attention_later ADD COLUMN first_at TEXT;
UPDATE attention_later SET first_at = until;
-- migration 14
-- Passkeys for people (WebAuthn). Each passkey has its own token row, so a
-- browser session started with it is bound, ended and revoked like any other.
CREATE TABLE passkey (
    id            TEXT PRIMARY KEY,
    participant   TEXT NOT NULL REFERENCES participant(id),
    credential_id TEXT NOT NULL UNIQUE,
    public_key    BLOB NOT NULL,
    sign_count    INTEGER NOT NULL DEFAULT 0,
    name          TEXT NOT NULL,
    token         TEXT NOT NULL REFERENCES token(id),
    created_at    TEXT NOT NULL,
    last_used_at  TEXT
);
CREATE INDEX passkey_participant ON passkey (participant);
CREATE TABLE passkey_challenge (
    hash        TEXT PRIMARY KEY,
    purpose     TEXT NOT NULL CHECK (purpose IN ('login', 'register')),
    participant TEXT,
    binding     TEXT,
    expires_at  TEXT NOT NULL
);
CREATE INDEX passkey_challenge_expires ON passkey_challenge (expires_at);
-- migration 15
-- Wake beacons: a secret address that only says "something new for you".
-- Only the hash of the secret is kept; a beacon is no token.
CREATE TABLE wake_beacon (
    id           TEXT PRIMARY KEY,
    participant  TEXT NOT NULL REFERENCES participant(id),
    hash         TEXT NOT NULL UNIQUE,
    label        TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT
);
CREATE INDEX wake_beacon_participant ON wake_beacon (participant);
-- migration 16
-- Confidential OAuth clients (client_secret_post / _basic): only the hash,
-- and the method they registered with, which the token endpoint enforces.
ALTER TABLE oauth_client ADD COLUMN secret_hash TEXT;
ALTER TABLE oauth_client ADD COLUMN auth_method TEXT;
-- migration 17
-- Quiet conversations: archived ones stay readable but leave the main list.
ALTER TABLE conversation ADD COLUMN archived_at TEXT;
-- Sorting messages into topics. A message's words, sender and time stay fixed;
-- it may change conversation only with a matching row in this append-only log,
-- so every move is traceable and can be undone.
CREATE TABLE message_move (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    message   TEXT NOT NULL REFERENCES message(id),
    from_conv TEXT NOT NULL,
    to_conv   TEXT NOT NULL,
    actor     TEXT NOT NULL,
    time      TEXT NOT NULL
);
CREATE TRIGGER message_move_no_update BEFORE UPDATE ON message_move
BEGIN SELECT RAISE(ABORT, 'moves are kept'); END;
CREATE TRIGGER message_move_no_delete BEFORE DELETE ON message_move
BEGIN SELECT RAISE(ABORT, 'moves are kept'); END;
DROP TRIGGER message_fixed;
CREATE TRIGGER message_fixed BEFORE UPDATE OF
    id, sender, sender_layer, sender_role, kind, text, reply_to, assignee,
    created_at, mentions ON message
BEGIN SELECT RAISE(ABORT, 'messages are fixed'); END;
CREATE TRIGGER message_moved_only_with_log BEFORE UPDATE OF conversation ON message
WHEN NOT EXISTS (
    SELECT 1 FROM message_move WHERE message = NEW.id AND from_conv = OLD.conversation
    AND to_conv = NEW.conversation AND seq = (SELECT max(seq) FROM message_move)
)
BEGIN SELECT RAISE(ABORT, 'messages are fixed'); END;
-- migration 18
-- MVD proofs (ADR 0004): an MVD role, by the id MVD gives it for the hub, acts as
-- one participant. Each link hangs on a token row that is never handed out:
-- revoking that token ends the link, and the audit names it like any token.
CREATE TABLE mvd_link (
    subject    TEXT PRIMARY KEY,
    token      TEXT NOT NULL UNIQUE REFERENCES token(id),
    role       TEXT NOT NULL,
    created_at TEXT NOT NULL
);
PRAGMA user_version = 18;
