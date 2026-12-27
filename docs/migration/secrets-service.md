# Migration plan: Secrets Service into the security domain

[Nederlands](secrets-service.nl.md)

Status: proposed. This is the written plan that the [ADR 0001 migration gate](../adr/0001-mvd-monorepo.md#migration-gate-per-service)
asks for before the Secrets Service (SS, repository `simple-ai-secrets-manager`) may move into
MVD's `security` domain. Each gate point below says what moves, how it is checked with
synthetic data, and how it is rehearsed once on the test machine. Examples use made-up names
only.

## What the Secrets Service is today

- **Vault file.** One SQLite database (schema version 3) in a private state directory. A
  32-byte master key comes in as the systemd credential `vault-master`. Three keys are derived
  from it with HMAC-SHA256: an envelope key, an index key and a token-authentication key.
- **Folders and entries.** Folder and entry names are stored as an HMAC index plus an
  encrypted name; values are AES-256-GCM blobs (12-byte nonce, then ciphertext) whose
  associated data binds each blob to its kind and place. A grant on a folder also covers its
  subfolders (`Infra` covers `Infra/backup`).
- **Tokens.** Three tables, all with the same columns (id, SHA-256 of the bearer value,
  encrypted scope, label, access, created, expires, revoked, an HMAC that seals the row, and
  the issuing admin token):
  - agent tokens `sas_…` with a list of folders (or every folder) and `read`, `write` or
    `read_write`;
  - policy tokens `sas_…` with a default access (or none) and per-folder rules, the most
    specific rule winning, `none` allowed as an override;
  - admin tokens `sasadm_…` that list folders, create folders and issue or revoke agent
    tokens (children expire no later than their admin token), but never read or write a
    secret. Revoking an admin token revokes the children it issued.
  An expiry of `-1` means "never".
- **Human.** One operator with a name and an scrypt password hash (N=2^14, r=8, p=1, 16-byte
  salt). Sessions live in memory only (four hours); revealing or editing a value needs a
  password re-check within the last five minutes, and reveals are limited to 12 a minute.
- **Interfaces.** The agent API `POST /api/v1/get`, `/put`, `/folders/create`,
  `/folders/list`, `/search`, `/tokens/list`, `/tokens/create`, `/tokens/revoke` (JSON in and out, a
  browser `Origin` is refused), and the human pages. It listens on loopback only; a reverse
  proxy may forward from devices on an allowlist.
- **Audit.** A capped table of (time, action, actor) without names or values.

## The target

- The `security` domain owns the vault. **The vault stays its own encrypted file with its own
  master key**, apart from MVD's main database, so a copy of MVD's database never holds a
  secret and the key never sits next to the data. The rewritten store reads and writes the
  exact SS format (same derivation labels, associated data and row seals): nothing is
  re-encrypted at cutover.
- **Who may do what lives in core.** Every SS token becomes a principal with core grants on
  vault scopes (`vault:<folder>`), checked through `Core.perform` like every other action.
  There is no second permission path.
- **New actions** (risk in brackets): `security.secret.read` (risky), `security.secret.write`
  (risky), `security.folder.read` (read), `security.folder.create` (write),
  `security.token.manage` (risky). Values are `risky` so that no wildcard or template hands
  them out; a person in the browser reads them under the same action after a fresh passkey
  sign-in (see [the security domain](../domains/security.md)).
- **Human use** moves to the MVD sign-in (passkey). Revealing or editing a value needs a fresh
  passkey confirmation (user verification) within the last five minutes, and reveals keep the
  limit of 12 a minute.
- **Crypto stays quantum-ready** (rule 3f). The vault uses only symmetric primitives:
  AES-256-GCM keeps about 128-bit strength against Grover's algorithm, HMAC-SHA256 and
  SHA-256 likewise, and scrypt is a memory-hard hash. There is no public-key cryptography at
  rest that Shor's algorithm could break. In transit the public entrances already negotiate
  the hybrid X25519MLKEM768 key exchange.

## Gate point 1: credentials and authority

Mapping, done by `mvd security import` (one transaction, dry run by default):

| SS                                   | MVD                                                                                     |
| ------------------------------------ | --------------------------------------------------------------------------------------- |
| agent token, folders `A`, `B`, read  | agent principal `vault-<first 8 hex of the token id>`; grants `security.secret.read` on `vault:A` and `vault:B` |
| agent token, every folder, read_write | grants `security.secret.read` and `security.secret.write` without a scope              |
| policy token, default read, `A` none | grant `security.secret.read` without a scope, excluding `vault:A` (see below)           |
| admin token                          | grants `security.folder.read`, `security.folder.create`, `security.token.manage`        |
| bearer SHA-256                       | the same digest, stored with `Identities.import_token_hash` (`via` bearer)               |
| label, created, expires, revoked     | kept exactly; `-1` becomes "no expiry"                                                   |
| issuing admin token                  | kept as a link, so revoking the admin token still revokes its children in one transaction |

- **Exactly the old reach, nothing more.** An imported principal gets only the grants above. It
  has no group, no role and no browser session, so it gains nothing in other domains. A
  child's expiry stays capped at its admin token's expiry.
- **Admin tokens issue rights they do not hold.** In SS an admin token can hand out read
  access without being able to read. Core does not let anyone grant what they do not hold.
  The plan keeps core's rule: `security.token.manage` lets the admin token ask the domain to
  issue, and the grant itself is made by the domain's own service principal `vault`, which the
  maintainer gives the secret rights once at install. The audit names both (`vault on behalf of
  agent:vault-…`).
- **Deny overrides need a small core change.** Core grants only allow. A policy token with a
  default and a `none` rule (read everything except `Private`) cannot be expressed with allow
  grants that also cover future folders. Core gets an `except` list of sub-scopes on a grant,
  in its own pull request with tests, before the import. The import refuses a policy it cannot
  map, and says which one.
- **Names.** Imported principals are named `vault-` plus eight hex characters of the SS token
  id; a collision with an existing name stops the import with a clear message (nothing is
  written).
- **Compatibility tests** (synthetic vault built with the SS code at a pinned commit): for every
  token kind, every folder, every subfolder, a future folder and each API call, the answer from
  SS and from MVD is the same (allow or deny, status and body). They run in CI.
- **Integrity.** SS seals each token row with an HMAC under the master key; core's token table
  has no such seal and relies on file permissions and the audited path. The import verifies
  every seal and refuses a row that fails. This is a deliberate, recorded trade-off.

## Gate point 2: passkeys

SS has no passkeys. Nothing to move.

## Gate point 3: passwords and sessions

- SS sessions live in memory only, so a restart already ends them: **people sign in once
  more**, now with their MVD passkey.
- **The SS password is not imported** (maintainer's decision, 18-12-2026). MVD has one
  sign-in, the passkey. The SS password stops working when SS is switched off; the operator
  signs in to the vault pages with the MVD passkey. This is the stated exception to the
  password promise of ADR 0001 decision 12 for this service.

## Gate point 4: OAuth

SS has no OAuth. Nothing to move. New AI clients reach secrets through MVD's MCP server with
their role, never with an SS token.

## Gate point 5: legacy interfaces

- **Same API.** `/api/v1/*` is served by a compatibility handler with the same methods, exact
  field sets, status codes and error bodies (`token_required`, `denied`, `not_found`,
  `invalid_request`, `ttl_hours_must_be_integer_1_to_720`, `unavailable`, `api_client_required`),
  the same refusal of a browser `Origin`, the same 128-character header limit and the same
  body limit. New `sas_` and `sasadm_` values are issued in the same format, so a client cannot
  tell the difference.
- **Same address.** Clients use the old loopback address and port. After SS stops, MVD opens a
  second listener on that exact address that answers only `/api/v1/*`. Any proxy route for the
  old name stays as it is and keeps the same device allowlist. The human pages of the old
  address answer with a redirect to MVD's vault page (only browsers follow it).
- **Tested** against the same synthetic fixtures as point 1, byte for byte on the JSON.

## Gate point 6: deliveries

SS sends no webhooks and has no queues. Nothing to move.

## Gate point 7: data and rollback

**Inventory first** (on the test machine, counts only, never names or values): number of
folders, entries, tokens per kind, live and revoked, with and without expiry, policies with a
`none` rule. That tells whether the core `except` change is needed now.

**Cutover** (rehearsed once on the test machine with a synthetic vault, then for real):

1. Write freeze: stop the SS service. Agents get "unavailable" for a short moment.
2. Consistent copy with SQLite's backup API into MVD's state directory; record its SHA-256.
3. Hand the same `vault-master` credential to the MVD unit (`LoadCredentialEncrypted=`, kept
   outside every state directory and backup); MVD reads systemd's root-owned 0400 or 0440
   credential file directly.
4. `mvd security import --apply`: verify every row seal, import tokens and grants (point 1).
5. Open MVD's listener on the old loopback address in probe mode: it answers only the
   synthetic probe token made for this check, so ordinary clients stay frozen.
6. Reconciliation, printing counts and pass or fail only: same folder and entry counts, every
   entry decrypts with the rewritten store, every token maps, and the probe does a synthetic
   read and write in a probe folder through the old address (then the probe token and folder
   are removed).
7. Switch the listener to normal mode: the write freeze ends.

**Rollback window: 14 days.** The vault file keeps the SS format, so values written after
cutover are already readable by SS. That ends when somebody saves the first
[details of an item](../domains/security.md#when-the-vault-file-changes) or replaces a value on the Vault page: from then on only
the backup from before goes back. Leave both until the window is over; programs may write as usual. During the window the domain also writes every token change
(issue, revoke, expiry cap) back into the SS token tables with valid row seals. Rollback:
put the security domain in a write freeze (the legacy listener, the vault page and the MCP
actions refuse writes, and in-flight writes finish), take a consistent final snapshot with the
SQLite backup API, close MVD's listener on the old address so SS can bind it again, put that
snapshot in place for SS, start SS, and keep MVD's vault writers
off from then on. Rehearsed before cutover,
including a token issued and one revoked on the MVD side. After 14 days without a rollback, SS
is switched off, its repository is archived with a pointer, and the write-back stops.

**Backups.** The vault file joins MVD's backup set (it is already encrypted); the master key
backup stays separate, as today.

## Build order

1. This plan (Codex review).
2. Core: `except` scopes on grants, if the inventory shows a policy that needs them.
3. Security domain: the rewritten vault store, actions, API and vault page, with the
   compatibility tests against synthetic SS fixtures.
4. `mvd security import` and the rollback write-back, rehearsed on the test machine.
5. Cutover on the maintainer's go, then the 14-day window.

Every step above is sensitive (secrets and access) and gets a Codex review before merge.
