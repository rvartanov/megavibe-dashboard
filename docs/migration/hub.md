# Migration plan: the hub's `/v0` API into MVD

[Nederlands](hub.nl.md)

Status: built. What is left is per installation: the cutover below, and after it the last step
(switching the listener and the old hub off). This is the plan for [ADR 0013](../adr/0013-entrances-hub-and-wiki.md)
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
- `mvd hub token revoke --data DIR --id ID` ends one imported hub token in MVD.
- The page Who lists the hub tokens that still work and when each was last used (written at most
  once a minute, from the moment MVD has this list); `GET /api/communication/hub-keys` gives the
  same, with `core.principal.read`. It counts calls on this listener only, not on the old hub.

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
| `POST /v0/attention/act` | yes | `Service.attention_act`: `read` on `conv:<id>`, `accept`, `done`, `refuse` on `task:<id>`; `later` and `back` give 400 (a person sets things aside on the Reception, ADR 0025 decision 16) |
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
| `/v0/handbook/proposals*` | no | use `hb_propose`, `hb_proposals`, `hb_review` on MVD's `/mcp` |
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
| `hb_propose`, `hb_proposals`, `hb_review` | the same names on MVD's `/mcp` ([docs](../domains/docs.md), Proposals); `docs.page.read` to see, `docs.page.propose` to propose, `docs.page.write` to decide |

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
  `invalid`, `conflict`, `rate_limited`, `too_large`) with MVD's message. A body over 64 KB is
  refused without reading the rest; one that MVD cannot use (no JSON, nested too deeply, half a
  character, a number that is too large) gives `400 invalid`.
- **Revoking.** A token revoked in the old hub after the import is not revoked in MVD: revoke
  it in both (`mvd hub token revoke` and the hub), because `/v0/aria/check` still reads the
  hub's own table.
- **Wiki answers have another shape: this breaks an agent that reads the hub's fields.** The
  bodies are those of MVD's `hb_*` and `reg_*` tools. Lists come inside an object (the page
  list as `{"pages": [...]}`, an entry's history as `{"register", "key", "versions"}`, the page
  history as `{"path", "versions": [...]}`, the log as `{"lines": [...]}`, the values as
  `{"values": [...]}`) where the hub gave a bare list, and a page has no `class`, `domain` or
  `may_edit`. An agent that takes these apart is changed before the cutover; one that only
  reads the text of the answer keeps working.
- **Trusted participants** read every conversation in the hub. In MVD everyone, also an
  administrator, reads only the conversations they are a member of.
- **Smaller differences.** `/me` lists only spaces that hold a conversation. Times end in
  `+00:00` instead of `Z`. Conversations have no `archived_at`. In a conversation's `members`
  a person's `kind` is `person`, elsewhere `human`. Lists can come in another order. A
  conversation you are not in answers `404` where the hub answered `403`; a domain that does
  not exist answers `403` where the hub answered `404`. Paths outside `/v0` answer in another
  error shape.

## Not moved now, and who serves it

The old hub keeps running for these until a later step, on its own routes behind the proxy:

- **`/v0/aria/check`: critical infrastructure, must not break.** The shell tunnel's proxy asks
  it before every tunnel. It stays on the old hub, which keeps its own token table, so the
  same tokens keep passing. The proxy must keep sending this path to the old hub. A rehearsal
  checks it before and after the switch. Machine access through MVD
  ([ADR 0016](../adr/0016-machine-access.md)) replaces that tunnel; once it is off, nothing asks
  this path any more.
- OAuth clients and the hub's `/mcp`, web sessions and passkeys, beacons and wake routes.
- Agents that call the hub's `/v0` with an MVD proof instead of a hub token (only where the hub
  has MVD sign-in set up): the listener takes hub tokens only, so they move to MVD's `/mcp`.

Because the old hub keeps its own copy of conversations and the handbook, **after cutover it
must no longer serve them** (no split between two copies). So before cutover
everything is ready for MCP clients to move to MVD's `/mcp` and people to MVD's pages, and
wake is set up in core wake; they move at the switch itself (step 4 below), because the import
refuses once anyone has written conversations or pages in MVD. Until then, cutover waits.

## Granting rights after the import

The import gives nobody rights: until a principal has grants, the kept routes refuse it
(`403`; only `/v0/me` and `/v0/health` answer). This step cannot be skipped, and a check with a
token only means something after it.

There is no command or page for it. An administrator calls
`POST /api/core/principals/{id}/grants` (ids from `GET /api/core/principals`) with
`{"role": ...}` or `{"pattern": ...}` and optionally `scope` and `mode`. This table follows
what a participant had in the hub; where MVD cannot match it exactly is below the table:

| In the hub | Grants in MVD |
| --- | --- |
| layer "view" in domain `ops` | patterns `communication.conversation.read` and `communication.task.status`, scope `conversation:ops` |
| layer "advise" in `ops` | role `conversation-member`, scope `conversation:ops` |
| layer "manage" in `ops` | role `conversation-lead`, scope `conversation:ops` |
| member of a circle or private conversation in `ops`, with no layer there or only "view" | patterns `communication.conversation.read`, `communication.message.write` and `communication.task.status`, scope `conversation:ops/<cv id>`, for each such conversation |
| creator of a circle in `ops` without "manage" there, while still a member | also pattern `communication.member.manage`, scope `conversation:ops/<cv id>` |
| every active participant (handbook) | patterns `docs.page.read`, `docs.register.read`, `docs.log.read`, `docs.log.write` |
| owner of an "own" page, or "manage" in the domain of a "domain" page | pattern `docs.page.write`, scope `page:<path>` (a register: `docs.register.write`, `register:<name>`) |
| role `admin` | role `docs-keeper` with all house rules rows; conversations as above |
| role `trusted` | role `docs-keeper` with all house rules rows, and role `conversation-lead` without a scope |
| house rules, pages: `rules`, `standards`, `roles`, and every other page of class "rules" | for each: pattern `docs.page.write`, scope `page:<path>`, mode `approve` |
| house rules, registers: every register of class "rules", such as `roles` | for each: patterns `docs.register.write` and `docs.register.define`, scope `register:<name>`, mode `approve` |

- **Do not use `docs-reader` for members**: it includes `docs.value.read`, and the hub showed
  the values to `admin` and `trusted` only.
- **Give the house rules rows first, then `docs-keeper`**, and never the role without them: if
  the step stops half-way, nobody is left with free hands on the house rules. MVD has no page
  class, and `docs-keeper` writes every page and register. The strictest mode wins, so these
  rows make a change of a house rule wait for a person's approval, as in the hub. The listener
  cannot carry an approval and refuses such a change (`403 approval_required`); it goes through
  MVD's `/mcp`. The hub's shortcut (the platform admin writes a house rule with a source) is
  gone. Mode `report` instead of `approve` would allow it at once, for every such principal,
  and tell the maintainer afterwards: wider than the hub, so only on the maintainer's word.
- **Rule registers.** In the hub a trusted person changed these directly, and an `admin` or a
  trusted agent not at all. In MVD all three can only ask, and a person approves.
- **Who approves.** The MVD administrator, not every trusted person of the hub.
- **A page grant also covers every page under it**: `page:team` covers `page:team/x`, also a
  page that does not exist yet. In the hub it did not. Where another page exists under the
  path, decide per case before giving the grant; where a house rule does, do not give it.
- Pages of another class under `rules`, `standards` or `roles` wait for approval too.
- A message of kind `task` is a task on a board too. A board with 1,000 open tasks takes no more:
  the message is then refused with `409`.
- A trusted participant no longer sets the status of someone else's task.
- A participant switched off in the hub gets no grants.

## Cutover and rollback

`DIR` is MVD's data directory. MVD and the hub both listen on port 8470 by default, and the
old hub keeps running for `/v0/aria/check`, so on one machine one of them needs another port
(`--port`), as does the `/v0` listener.

1. **Rehearse on a copy**, with a test MVD.
   1. Copy the hub database with SQLite's backup API, and issue two check tokens on the copy
      (`hub --db COPY token NAME --label check --days 1`): one for a participant who gets
      rights, one for an active participant you give none in this rehearsal.
   2. Create the administrator first: `mvd init --data DIR --admin NAME`, with a name in MVD's
      spelling (`admin-a`, not `Admin A`) **that no hub participant has**, also not once the
      import has put the hub's names in that spelling (`Admin A` becomes `admin-a`). The import
      matches by name: a participant with that name becomes the administrator, so its old hub
      tokens get the administrator's rights, and nobody can give it the grants above (nobody
      grants rights to themselves).
   3. `mvd hub import --data DIR --hub-db COPY` (dry run, counts only). Read "matched to an
      existing principal by name": in a fresh MVD it must be 0; for an MVD that already runs,
      see step 2. Then again with `--apply`.
      Then `mvd tasks import --data DIR --waiting-owner NAME`, first as a dry run and then with
      `--apply`: every conversation task and every open entry of the register `waiting` gets its
      task ([tasks](../domains/tasks.md)). It changes nothing in what the hub import wrote.
   4. Start `mvd serve --data DIR --hub-compat 127.0.0.1:PORT`.
   5. Give the rights (the section above).
   6. Check with the first token that `/v0/me`, a read, a post and a handbook write answer, and
      with the second that a read gets `403`. The old hub does not know these tokens: check
      `/v0/aria/check` there with an existing token that has tunnel access.
2. **Before the stop.** Set up the production MVD (`mvd init`, with the same care for the name;
   for an MVD that already runs, see below) and write down the grants per participant, so that
   giving them takes minutes. Decide or withdraw the open handbook proposals in the hub: the
   import leaves them out. Put every watcher (beacon, webhook, push) on core wake: after the
   switch the old hub gets no new messages, so it wakes nobody any more, without an error. List
   the agents that use an MVD proof (made with `hub mvd-link`; the hub has no command that
   lists them: read table `mvd_link` in a copy, with `token` for the participant and for
   whether it is revoked; a blocked participant's link does not work). Find every client that
   calls the hub's own port on the machine instead of the proxy, and move it to the proxy's
   address: nothing else can keep it off the old copy. List every timer or script that runs the
   hub's own command line (`handbook-import`, `handbook-export`, `conv-*`): it works on the
   database directly, past the proxy. Move the old hub to a new port and change the proxy with
   it; check `/v0/aria/check` through the proxy. The hub's old port is for MVD's `/v0`
   listener.
   **An MVD that already runs** keeps its administrator (`mvd init` refuses it), so rehearse
   with a copy of its data directory too. The import refuses, also in the dry run, when its
   docs or conversation tables hold data. The dry run only counts the matches by name, so find
   out who they are: put the names in the hub's `participant` table in MVD's spelling and
   compare them with `GET /api/core/principals`. That spelling is: lower case, each run of
   spaces or tabs a `-`, `ß` as `ss`, every sign other than `a-z`, `0-9`, `.`, `_` and `-` left
   out, then any `.`, `_` or `-` at the start dropped, cut at 48 characters. The number you
   find must be the number the dry run prints; if it differs, do not import. Each match must be
   the same person or agent. Its old hub tokens get every right that principal already has in
   MVD. Is that more than the table above gives (always so for the administrator), then its hub
   tokens must not work in MVD: revoke them **on the copy, before the import** (`hub --db COPY
   revoke ID`, one per token; the ids: `SELECT t.id, t.label FROM token t JOIN participant p ON
   p.id = t.participant WHERE p.name = 'NAME' AND t.revoked_at IS NULL`, with NAME as the hub
   spells it; no rows for a participant who has tokens means the name is wrong). They stay
   valid in the old hub, for the shell tunnel and a rollback; keep them on a list, "revoked in
   MVD only". That participant uses MVD's own sign-in from then on.
3. **Short stop.** Make the proxy refuse the hub's paths except `/v0/aria/check`, switch off
   the timers and scripts from step 2 and stop the hub, so that open connections end too. Issue
   one check token per kind of participant (`hub --db FILE token NAME --label check --days 1`,
   with the hub's own database file), because MVD keeps hashes only. Take a fresh consistent
   copy and start the hub again on its new port, for `/v0/aria/check`; this check is down for
   those seconds, so do it when nobody opens a tunnel. Then, for an MVD that already runs,
   revoke on this fresh copy as in step 2, and look the ids up again in it and bring the list
   up to date: a token issued since the rehearsal is a new row (a check token of such a
   participant is revoked too, and gets `401` in MVD). Then the dry run, with its matches by
   name, `mvd hub import --data DIR --hub-db COPY --apply`,
   `mvd tasks import --data DIR --waiting-owner NAME --apply`, start MVD with `--hub-compat` and
   give the rights. Check with the check tokens, then revoke those in both (`hub --db FILE
   revoke ID` and `mvd hub token revoke --data DIR --id ID`; for one already revoked on the
   copy MVD says there is no live token, which is right), and check that the old hub's newest
   message (`max(seq)`) and number of page versions are still those of the copy, before the
   switch.
4. **Switch.** The proxy sends the hub's `/v0` paths to MVD's listener, and to the old hub
   exactly `/v0/aria/check`, plus the beacon paths while something still asks them (they
   answer, but never signal again). Never its `/mcp`, `/oauth/*`, `/v0/session*` or web pages:
   those write conversations and the handbook. MCP clients, agents with an MVD proof and people
   move to MVD now. The hub has no setting to serve only some routes: **only the proxy** keeps
   its clients off the old copy, and its command line is from now on used only to revoke, block
   and lower rights. So the old hub listens on the local machine only, and the proxy sends it a
   list of named paths, never "everything else". Check that a post to the hub's address through
   the proxy arrives in MVD. Then, and again after a day, compare the old hub with the copy
   again as in step 3.
5. **Rollback window: 14 days.** The old hub's database is kept next to the copy; only tokens,
   switched-off participants and the audit log may still change, and at a rollback layers and
   page ownership.
   - **Revoke in both, always**, except the list "revoked in MVD only" from step 2; a token on
     that list that must end everywhere is revoked in the hub too and leaves the list. The hub
     does not know what was revoked in MVD. A token revoked only with `mvd hub token revoke`
     works again after a rollback, and until then still passes `/v0/aria/check`. Revoke it in
     the hub too, at the same moment, and keep a list of what was revoked. The same goes for a
     principal switched off in MVD: switch the participant off in the hub, and the other way
     round. Read the warning about blocking below first.
   - **Rollback:** first compare the revoked tokens and switched-off principals in MVD with the
     hub and revoke or block there what is missing (not what is on the list "revoked in MVD
     only"). Do the same for anyone whose rights were narrowed in MVD, because the hub's own
     rights count again: a layer with `hub grant DOMAIN NAME LAYER`; page ownership with `PUT
     /v0/handbook/meta` on the hub's own port and a trusted person's token. For the role
     `admin` or `trusted` the hub has no command: block the participant (`hub block NAME`)
     until the maintainer has the role changed in the database. A blocked participant can open
     no new shell tunnel (the hub does not close an open one). The command line cannot unblock:
     only another trusted participant can, for an `admin` or `trusted` one (`POST
     /v0/participants/{id}/unblock` on the hub's own port). So never block the last trusted
     participant, nor the one whose tunnel you work through. Then **stop writing in MVD**:
     restart `mvd serve` without `--hub-compat` (all of MVD is away for a moment), and take
     away every right that covers `docs.*` or `communication.*` from every principal except the
     administrator, also the ones given later, through a role or group, or with the role
     `admin` or the pattern `*`. Keep the list. Own rights: `GET
     /api/core/principals/{id}/grants`; those of a role: `GET /api/core/estate/roles` (the
     Roles page shows them without ids); remove both with `DELETE /api/core/grants/{id}`. **The
     `approve` rows of the house rules go last**, after every role and every other right: the
     other way round a principal has free hands on the house rules in between. This is needed
     because MCP clients and people write through MVD's `/mcp` and pages, not through the
     listener. Then point the proxy back at the old hub for every path, and move MCP clients,
     agents with an MVD proof and people back. Switch the timers from step 2 on again.
   - **What is lost:** everything written in MVD after the switch (messages, task status,
     pages, registers, log lines) is not written back to the hub.
   - **A second cutover** after a rollback starts again at step 2 with a fresh MVD data
     directory (`mvd init` included): the import runs only into empty tables. Whatever else MVD
     kept in the old directory does not come along, so on an MVD that is already used for other
     domains a second cutover needs its own plan first.
6. After 14 days without rollback, and once every agent has moved, the listener is switched
   off on the maintainer's word and the hub repository is archived with a pointer. The old hub
   itself can stop when nothing asks `/v0/aria/check` and the beacon paths any more.

## Build order

1. This plan, the token import and the listener for the kept routes (this step).
2. Wake and `/v0/wait` on core wake; MCP clients moved to MVD's `/mcp`. The code part is
   done: `/v0/wait`, `/v0/participants`, `/v0/attention/act` and the MCP tools `hub_wait`,
   `hub_me`, `hub_participants`, `hub_attention_act`. Setting up wake options in core wake
   and moving each MCP client are operator steps.
3. Rehearsal on the test machine, then cutover on the maintainer's yes.
