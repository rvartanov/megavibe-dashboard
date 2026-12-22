# Migration plan: the hub's `/v0` API into MVD

[Nederlands](hub.nl.md)

Status: proposed. This is the plan for [ADR 0013](../adr/0013-entrances-hub-and-wiki.md)
section D (decisions 12 and 13): agents keep calling the hub's address with their **old hub
tokens and paths** until each has moved to MVD; then the listener is switched off on the
maintainer's word. It follows the [vault's compatibility listener](secrets-service.md) (gate
point 5): a second, small listener next to MVD that answers only the old paths. Examples use
made-up names only.

## What moves in this step

- `mvd hub import` also imports the hub's **bearer token hashes** (SHA-256, never a plain
  token) into a compatibility table of the communication domain, each mapped to the
  principal its participant became.
- `mvd serve --hub-compat HOST:PORT` opens the **`/v0` compatibility listener**: its own small
  app in a thread next to the main server. It answers the routes marked "kept" below with the
  hub's request shapes, and only to an `Authorization: Bearer <hub token>`.
- `mvd hub token revoke --id ID` ends one imported hub token in MVD.

## Token plan

1. **Hashes only.** The hub keeps `sha256(token)` per token row (`token` table: id,
   participant, hash, label, created, expires, revoked). The import copies those columns into
   `comm_hub_token`, with the participant replaced by its MVD principal. A plain token never
   exists in MVD. Rows that are not handed-out bearer tokens are left out and counted: OAuth
   access tokens (a row with a `parent`), the rows behind passkeys and MVD links.
2. **Never more than the principal.** A hub token is only a way to say *which principal* is
   calling. Every call runs through the domain's own service or tool, so through
   `Core.perform` with that principal's **current** MVD grants, membership checks and audit,
   as on `/mcp`. There is no second permission path: the hub's roles (`admin`, `trusted`) and
   domain layers are not carried over as rights. Hub tokens have no per-token scope in schema
   18, so there is nothing to narrow; a later scope could only narrow, never widen.
3. **Expiry and revocation.** An expired or revoked token, a token of an inactive principal,
   and an unknown token all get the same `401 unauthorized`. Revoked in MVD (`mvd hub token
   revoke`) is revoked on the listener at once. The hub's 30 failed attempts per client
   address in 10 minutes give `429 too_many_attempts` for 10 minutes, as before.
4. **Separate doors.** The listener accepts only hub tokens: an MVD token, a cookie or any
   other `Authorization` is refused there. A hub token is refused on MVD's own listeners (it
   is not in core's token table).

## Inventory: hub routes

Kept routes answer with the hub's field names where MVD's services allow; the gaps are in the
next section. "Service" names the call that does the work (each goes through `Core.perform`).

| Hub route | Kept | MVD call / reason |
| --- | --- | --- |
| `GET /v0/health` | yes | no token, `{"ok": true}` |
| `GET /v0/me` | yes | principal; `domains` from the caller's MVD grants per space |
| `GET /v0/inbox`, `POST /v0/inbox/seen` | yes | communication `Service.inbox`, `mark_seen` |
| `GET /v0/attention` | yes | communication `Service.attention` |
| `POST /v0/attention/act` | yes | `Service.attention_act`: `read` on `conv:<id>`, `accept`, `done`, `refuse` on `task:<id>`; `later` and `back` give 400 (no "later" marks in MVD yet) |
| `GET /v0/conversations`, `POST /v0/conversations` | yes | `Service.conversations`, `start` |
| `GET/POST /v0/conversations/{id}/members` | yes | `Service.read` (members), `add_member` |
| `GET/POST /v0/conversations/{id}/messages` | yes | `Service.read`, `post` |
| `POST /v0/conversations/{id}/read` | yes | `Service.mark_read` |
| `POST /v0/messages/{id}/status` | yes | `Service.task_status` |
| `GET /v0/handbook`, `/handbook/page`, `/handbook/search` | yes | docs tools `hb_list`, `hb_read`, `hb_search` |
| `PUT /v0/handbook/page`, `POST /v0/handbook/restore` | yes | `hb_write`, `hb_restore` |
| `GET /v0/handbook/history`, `/handbook/diff` | yes | `hb_history` |
| `GET/POST /v0/handbook/log` | yes | `hb_log_read`, `hb_log` |
| `GET/PUT /v0/handbook/values` | yes | `hb_values`, `hb_value` |
| `GET /v0/registers`, `/registers/checks`, `/registers/components/order` | yes | `reg_list` |
| `GET/PUT /v0/registers/{name}` | yes | `reg_list` (name), `reg_define` |
| `GET/PUT /v0/registers/{name}/entries/{key}` | yes | `reg_history`, `reg_write` |
| `PUT /v0/handbook/meta` | no | MVD has an owner only, no page class or domain; use `hb_meta` on MVD's `/mcp` |
| `/v0/handbook/proposals*` | no | MVD's review of proposals arrives in its own change |
| `GET /v0/wait` | yes | `Service.wait`: the hub's long poll, see below |
| `/v0/stream`, `/v0/conversations/{id}/stream` | no | streams: use `/v0/wait`, or core wake (ADR 0009) |
| `GET /v0/participants` | yes | `Service.participants`: the caller and the members of the conversations it may read |
| other `/v0/participants*`, `/v0/profile`, `/v0/domains*` | no | principals, grants and roles are managed in MVD |
| `POST /v0/participants/{id}/tokens`, `DELETE /v0/tokens/{id}` | no | tokens are issued in MVD; `mvd hub token revoke` |
| `/v0/session*`, `/v0/passkeys*` | no | replaced by MVD sign-in (passkeys) |
| `/oauth/*`, `/.well-known/oauth-*`, `/v0/oauth/*` | no | replaced by MVD OAuth on MVD's `/mcp` |
| `/mcp` | no | MVD's `/mcp` has the same tool names |
| `/v0/wake*`, `/v0/wake/routes*`, `/v0/wake/beacons*`, `/v0/beacon/{secret}` | no | to core wake (ADR 0009), later step |
| `GET /v0/aria/check` | no | **critical**: stays on the old hub, see below |

Any other path answers `404 not_found`, a known path with another method `405`.

## Inventory: hub MCP tools

MCP is not served on the compatibility listener. MVD's own `/mcp` already has these names:
`hub_conversations`, `hub_read`, `hub_post`, `hub_start`, `hub_invite`, `hub_task_status`,
`hub_inbox`, `hub_mark_seen`, `hub_attention`, `hb_list`, `hb_read`, `hb_search`,
`hb_history`, `hb_write`, `hb_restore`, `hb_log`, `hb_log_read`, `reg_list`, `reg_write`,
`reg_define`, `hub_me`, `hub_participants`, `hub_wait` and `hub_attention_act`. The others
went elsewhere:

| Hub tool | In MVD |
| --- | --- |
| `hub_profile`, `hub_set_profile` | principals are managed in MVD (Access); `hub_me` and `hub_participants` give id, name and kind |
| `hub_wake_settings`, `hub_wake_routes` | core wake (ADR 0009): wake options per principal, set with `/api/core/wake` ([wake](../wake.md)) |
| `hb_propose`, `hb_proposals`, `hb_review` | MVD's own proposals and approvals (`mvd_propose`, `mvd_proposal` on any tool call), in its own change for the wiki |

An MCP client moves by connecting to MVD's `/mcp` with MVD OAuth or a role token; its hub OAuth
grant is not carried over.

## Known differences on kept routes

- **Ids.** Conversations keep their hub form `c_<hex>` on the listener (MVD stores `cv_<hex>`;
  both are accepted). Participants are shown by their hub id `p_…` where they had one, and
  either id is accepted in `members`, `assignee`, `mentions` and `participant`.
- **Names.** A participant's name is MVD's spelling (lower case, `-` for spaces).
- **`/me`**: `role` is always `member` (MVD has no platform roles); `domains` lists each space
  with `view`, `advise` or `manage`, worked out from the caller's MVD grants.
- **Messages** have no `sender_layer` or `sender_role`; they carry MVD's `role` instead.
- **Inbox** has no `seen`: MVD keeps a read marker per conversation.
- **Attention** lists only mentions, private messages and tasks: `counts.decide`,
  `counts.waiting` and `later` are there but always empty. Unread messages older than 14 days,
  which the hub left out, are listed too. The hub's `up_to` of a mention is the newest unread
  message of others in that conversation, not the mention itself; MVD answers the same.
- **Waiting** (`GET /v0/wait`, `hub_wait`) takes the hub's `after` (default: the newest
  message now), `scope` (`direct`, the default: private conversations, mentions and tasks for
  the caller; `all`: everything in the conversations it may read) and `timeout` (1 to 55
  seconds, default 50), and answers `{"messages": [...], "up_to": seq}` as soon as there is
  something for the caller, or empty after the timeout. A new message wakes every waiter at
  once; a waiter also looks every 2 seconds. The caller's own messages and conversations it
  is not a member of, or has no read grant for, never show; `up_to` still moves past them. At
  most 4 open waits per principal and 16 in all (`429 too_many_streams`). The token is
  checked again on every look, so revoking it ends the wait with `401`. Bad parameters give
  `400 invalid`.
- **Participants** (`GET /v0/participants`, `hub_participants`) lists the caller and the
  members of the conversations it may read, not everyone: the directory stays behind
  `core.principal.read`.
- **Public conversations** do not exist in MVD: `visibility: public` is refused (400).
  The import makes an existing one a circle of the participants who could read it in the hub;
  who joins the space later has to be added.
- **Approvals.** Where a grant asks for an approval or a proposal, the listener answers
  `403` with error `approval_required`: the old API cannot carry one. Use MVD's `/mcp`.
- **Errors** keep the hub's shape and codes (`unauthorized`, `forbidden`, `not_found`,
  `invalid`, `conflict`, `rate_limited`) with MVD's message.
- **Revoking.** A token revoked in the old hub after the import is not revoked in MVD: revoke
  it in both (`mvd hub token revoke` and the hub), because `/v0/aria/check` still reads the
  hub's own table.
- Response bodies of the wiki routes are those of MVD's `hb_*` and `reg_*` tools.

## Not moved now, and who serves it

The old hub keeps running for these until a later step, on its own routes behind the proxy:

- **`/v0/aria/check`: critical infrastructure, must not break.** The shell tunnel's proxy asks
  it before every tunnel. It stays on the old hub, which keeps its own token table, so the
  same tokens keep passing. The proxy must keep sending this path to the old hub. A rehearsal
  checks it before and after the switch.
- OAuth clients and the hub's `/mcp`, web sessions and passkeys, beacons and wake routes.

Because the old hub keeps its own copy of conversations and the handbook, **after cutover it
must no longer serve them** (no split between two copies). That means before cutover: MCP
clients move to MVD's `/mcp`, people use MVD's pages, and wake is set up in core wake. Until
then, cutover waits.

## Cutover and rollback

1. **Rehearse on a copy.** Copy the hub database with SQLite's backup API, run
   `mvd hub import --hub-db COPY` (dry run, counts only), then `--apply` into a test MVD, and
   start `mvd serve --hub-compat 127.0.0.1:PORT`. Check with a synthetic token that `/v0/me`,
   a read, a post and a handbook write answer, and that `/v0/aria/check` still answers on the
   old hub.
2. **Short stop.** Stop the hub, take a fresh consistent copy, `mvd hub import --apply`.
3. **Switch.** Start MVD with `--hub-compat` on the address the proxy sends the hub's `/v0`
   paths to; the proxy sends `/v0/aria/check` (and the routes still on the hub) to the old
   hub, started again for those only.
4. **Rollback window: 14 days.** The old hub's database is kept untouched next to the copy.
   Rollback: stop MVD's listener, point the proxy back at the old hub for every path. What was
   written in MVD after cutover is not written back to the hub (an open question).
5. After 14 days without rollback, and once every agent has moved, the listener is switched
   off on the maintainer's word and the hub repository is archived with a pointer.

## Build order

1. This plan, the token import and the listener for the kept routes (this step).
2. Wake and `/v0/wait` on core wake; MCP clients moved to MVD's `/mcp`. The code part is
   done: `/v0/wait`, `/v0/participants`, `/v0/attention/act` and the MCP tools `hub_wait`,
   `hub_me`, `hub_participants`, `hub_attention_act`. Setting up wake options in core wake
   and moving each MCP client are operator steps.
3. Rehearsal on the test machine, then cutover on the maintainer's yes.
