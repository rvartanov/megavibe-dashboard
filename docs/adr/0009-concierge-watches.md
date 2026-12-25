# ADR 0009: The Concierge watches the estate and proposes the fix

- Status: accepted, 20-12-2026 (the maintainer agreed; built in the order below)
- Builds on: [ADR 0003](0003-roles-and-entities.md) (roles, modes, proposals),
  [ADR 0004](0004-concierge.md) (threads, the instruction route, waking),
  [ADR 0006](0006-central-routes-dns-certificates.md) (routes per machine, DNS on request),
  [ADR 0008](0008-focus.md) (MVD is the estate as seen and run by its Concierge)
- Amended by: [ADR 0023](0023-concierge-inside.md) from its step 3: which changes wait for an approval
- Nederlands: [0009-concierge-watches.nl.md](0009-concierge-watches.nl.md)

## Context

ADR 0008 makes the Concierge the heart of MVD: it watches and manages the estate, and the
dashboard shows what it watches. Today the Concierge has threads and a proposal queue
(ADR 0004 steps 1 and 2). The things it should watch already exist in other domains:
monitoring opens and closes incidents, an agent reports its machine (and goes silent), a route
apply on a machine can fail and pause that machine, and an agent reports the certificates its
Caddy presents. Nobody brings these together into "this needs attention, this is what I
propose". ADR 0004 also designed the instruction route (decision 6) and waking (decision 7),
neither built yet.

## Decisions

1. **A signal becomes a case.** Domains publish events for what may need attention; the
   Concierge domain listens and keeps a **case** per subject and kind, for example "check
   `web-a` is down", "machine `server-a` has not reported for 15 minutes", "route apply on
   `server-a` failed, changes paused", "certificate for `app.example.test` expires in 10 days".
   A case has a kind, a subject, when it opened, its state (open or closed), its signals in
   order and notes. One open case per subject and kind: a new signal is added to it, not a new
   case. A case closes by itself when its signal clears (the check recovers, the machine
   reports, the apply succeeds, a new certificate is seen), or when a person or the Concierge
   closes it with a note. Domains do not call the Concierge; they only publish events.
2. **First signals.** Monitoring incidents (opened, closed); a machine silent for longer than
   three of its poll intervals, and back; a failed route apply (machine paused) and its resume;
   a certificate on a machine that expires within 14 days. More kinds come with the domains
   that own them.
3. **What the Concierge may do with a case.** It reads what its role may read (monitoring
   state and history, a machine's report and routes, the DNS overview) through MCP tools, and
   writes notes on the case. To change something it calls the registered action for it, such
   as "go back one change" on a machine's routes, "resume changes", or a DNS change. The
   `concierge` role holds these estate actions in mode `approve`: the call becomes an approval
   request that shows the exact action, and it runs only when the maintainer confirms it with a
   passkey. So the Concierge can propose every fix and carry out none alone. The maintainer
   can lower a mode for a kind of action later (for example `report` for resuming a machine)
   through the normal grants; nothing here bypasses them.
4. **On request, the instruction route.** ADR 0004 decision 6 is built as designed: a message
   the maintainer writes in a passkey session, in the maintainer's own thread with the Concierge, lets the
   Concierge call actions with the maintainer's rights for that message only, each audited as
   on behalf of the maintainer with the message id. A risky action in mode `approve` still asks
   for the passkey. This is how "change this DNS record" or "add this route" is asked.
5. **Waking.** A new case, a new signal on an open case that the Concierge has not seen, or a
   thread message wakes the entity that fills `concierge`, through its wake options (ADR 0004
   decision 7): a signed webhook that says only "something waits", a scheduled round, or none.
   The same wake options serve every agent entity, so "waking per agent" (ADR 0008) is this
   one mechanism.
6. **The dashboard shows the cases.** The start page shows open cases first, with the
   Concierge's last note and any approval waiting for the maintainer; the Concierge page lists
   all cases. A case links to the page of its subject.
7. **Without AI.** Cases open and close without AI; the maintainer sees them, can close them
   with a note and can do the fix from the subject's page. Monitoring notices need no AI
   either: also with the agents first, plain times decide when people are told after all. When
   no AI fills the role, a case shows that nobody has looked at it yet, never a made-up
   analysis.
8. **Data, not orders.** A signal's text is data: summaries from our own checks, names from
   our own store, and anything an agent reported is shown as untrusted text. No signal and no
   note grants anything. The Concierge never sees secrets through a case. At most 200 open
   cases; beyond that the oldest kinds are merged into one case "too many signals".

## What this ADR does not decide

- Acting without approval on a class of fixes (for example restarting a service): a later
  grant per action, decided by the maintainer when the proposals have proven themselves.
- The task list (kanban): it can show cases as cards later; it is its own design.
- New watching (new monitor types, logs): belongs to monitoring and the agent.

## Consequences

- The Concierge domain gets case tables, event subscribers and MCP tools for cases; the system
  domain publishes machine and apply events; the agent report's certificate expiry is read for
  signals.
- The `concierge` role template gets the estate read actions in mode `free` and the estate
  change actions in mode `approve`.
- The instruction route is the one place where an AI acts with the maintainer's rights; it is
  narrow and fully audited (Codex review when built).
- One wake mechanism for every agent entity.

## Build order

1. Cases: storage, the subscribers for monitoring and machines, the list on the start page and
   the Concierge page; closing with a note (no AI needed).
2. MCP tools for cases and the estate read tools for the Concierge; the role template with the
   change actions in mode `approve`.
3. The instruction route (ADR 0004 decision 6). Sensitive: Codex review.
4. Wake options per entity: webhook and scheduled round, first for `concierge`, then for every
   agent.
