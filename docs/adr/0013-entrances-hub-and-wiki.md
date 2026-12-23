# ADR 0013: Entrances, and the hub and estate wiki in MVD

- Status: proposed, 21-12-2026; built: entrances, conversations with the `/v0` listener, the wiki with registers, and the import
- Builds on: [ADR 0001](0001-mvd-monorepo.md) (migration gate), [ADR 0003](0003-roles-and-entities.md),
  [ADR 0004](0004-concierge.md), [ADR 0007](0007-agent-identity.md),
  [ADR 0008](0008-focus.md) (hub and estate wiki are core), [ADR 0010](0010-password-and-mail-recovery.md),
  [ADR 0011](0011-one-product.md)
- Changes: ADR 0010 "Consequences" ("MVD stays reachable on the private network only"): an
  entrance may be public, under the rules below. Whether and when one is opened is the
  maintainer's decision, separate from this ADR.
- Nederlands: [0013-entrances-hub-and-wiki.nl.md](0013-entrances-hub-and-wiki.nl.md)

## Context

The maintainer wants MVD finished before anything else: the hub (agent conversations, inbox,
waiting list, wake) and the handbook (estate wiki: pages, registers, values, decision log) must
move in. He also wants to reach MVD and connect AI services from anywhere, without the
tailnet, but simply: "a public portal and MCP access, with a passkey or a user name and
password with a second step" (passkeys are not always possible). Each address MVD answers on
may need its own front door.

Today every `--origin` is the same: every sign-in way, every page, every API. The hub runs on
its own public address with its own tokens, OAuth clients, passkeys and `/v0` API, used by
AI agents every day.

## Decision

### A. Entrances

1. **An entrance is an address MVD answers on, with a kind.** `private` (default) or
   `public`: `mvd serve --origin URL[=RPID] [--public-origin URL]`. Every entrance serves the
   same MVD: the whole portal and MCP. There is no second product and no page list per
   entrance.
2. **Passkeys follow the person.** An entrance may name a parent domain of its host as the
   passkey domain (`URL=RPID`, a suffix of the host on a label boundary with at least two
   labels), so a passkey made on one address works on all addresses under that domain.
3. **A public entrance has two front doors, nothing else.**
   - People sign in with a **passkey**, or with **name + password + second step**
     (authenticator code or mail code, ADR 0010). Both count as strong.
   - Agents use **MCP** with OAuth (ADR 0003 d.9 (a)) or a role token in the `Authorization`
     header on `/mcp`, and the token exchange (ADR 0007).
   - Closed on a public entrance: pasting a token into the sign-in page, one-time sign-in
     links (`mvd link` and mail recovery), MCP with the secret in the URL, and bearer tokens
     on `/api/*`. A leaked agent token then reaches MCP only, where every tool goes through
     the same permissions and approvals.
4. **Limits and notices on a public entrance.** The ADR 0010 limits stay (5 failures per
   person in 15 minutes, then 15 minutes wait; the per-client budget for every failed
   sign-in). In addition: a mail to the person on every successful sign-in through a public
   entrance and on every lockout, with the time and address it came in on; the audit names
   the entrance. Recovery stays on private entrances (and `mvd link` on the server).
5. **Private entrances are unchanged.** All sign-in ways, as today.
   A **local entrance** (`--local-origin URL`, added 23-12-2026) is one more kind, for a server
   at home: its private IP address or `.local` name on the home network, for when names, the
   internet or the private network do not work. It comes next to a private entrance, never
   alone.
   - A passkey belongs to a name, so it cannot work on an IP address. There is one front door:
     name, password and second step (strong, ADR 0010). Pasted tokens, one-time links, recovery
     and remembered devices are closed.
   - It is never an address to build on: no links, OAuth issuer, consent page or passkey domain.
   - Its `Origin` counts only for requests to that same address. Browsers share cookies between
     the ports of one name and also treat those pages as one site, so a page of another program
     on that name must not be able to drive MVD on its usual address. The proxy keeps MVD's
     cookies away from those programs.
   - Once there is one, every `Host` but the usual addresses follows these rules, so a made-up
     header opens nothing. A token on `/api` and MCP works as on a private entrance.
   - It sends no `Strict-Transport-Security`: that holds for every port of the name and would
     take the plain http pages of other programs away.
   - Https stays needed, with a certificate of the server itself.
6. **Opening one is an operator step with the maintainer's yes**: DNS, the proxy, and the
   flag. The proxy passes everything to MVD; MVD enforces the rules above itself.

### B. The hub in MVD (communication domain)

7. **Conversations, members, messages, mentions, inbox/attention, "waits on you" and task
   status** move into the `communication` domain, rewritten on `mvd.core`: participants become
   principals (people and agents), hub tokens become MVD tokens bound to their principal, hub
   domains become scopes, every action is registered with a risk level. The hub's wake routes
   and beacons map onto core wake (ADR 0009 step 4). A person gets a push for a mention or a
   private message (changed 22-12-2026; first it stayed off): the kind and the sender's name,
   never message text, held during quiet hours, and each person can turn it off (#153).
8. **Nav:** "Conversations" in the AI group; unread mentions and tasks join "Waits on you".
9. **MCP tools keep their names** (`hub_*`), so agents do not change prompts; their actions
   and grants are MVD's.

### C. The estate wiki in MVD (docs domain)

10. **Pages with versions, history, diff, restore, proposals and review, page meta (owner),
    registers with entries and checks, values, and the decision log** move into the `docs`
    domain. Same rule as today: a person's approved rule is written directly with its source;
    an agent proposes, or writes where its role allows. MCP tools keep their names (`hb_*`,
    `reg_*`).
11. **Nav:** "Wiki" in the Estate group; machine and service pages link to their wiki page;
    the Concierge reads it as context (ADR 0004 d.8). The daily copy to the handbook-copy
    repository continues from MVD.

### D. Moving without breaking (ADR 0001 gate)

12. **The old addresses keep working.** A `/v0` compatibility listener (like the vault's
    `/api/v1`) answers on the hub's current address with the old tokens, OAuth clients,
    passkeys and paths until every agent has moved; then it is switched off on the
    maintainer's word.
13. **One import, rehearsed first.** `mvd hub import --hub-db COPY [--apply]` runs once into
    empty tables, on a copy first; counts only in its output. Cutover with a short stop,
    rollback window of 14 days with the old hub kept stopped, not deleted.

## Consequences

- One sign-in, one set of roles and one audit for the estate, the hub and the wiki.
- A public entrance makes the sign-in page reachable from the internet. Against guessing:
  only strong sign-in, per-person lockout, a mail per sign-in; against a leaked agent token:
  MCP only.
- The hub repository gets fixes only until the cutover, then is archived with a pointer.
- The entrance code (A) can be built and tested now and stays unused until an entrance is
  opened.

## Build order

1. Entrances (A): `URL=RPID`, `--public-origin`, the closed doors, the mails. Codex review.
2. Wiki (C): docs domain storage, API, MCP tools, page; import of handbook tables.
3. Hub (B): communication domain storage, API, MCP tools, page; import of conversations.
4. `/v0` compatibility listener (D), rehearsal on a copy, cutover on the maintainer's yes.
