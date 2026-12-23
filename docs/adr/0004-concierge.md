# ADR 0004: The Concierge, a role with a lasting conversation

- Status: proposed, 18-12-2026; built: conversations, the page, acting on an instruction, and waking the agent
- Builds on: [ADR 0001](0001-mvd-monorepo.md) (AI is a layer, everything works without it),
  [ADR 0003](0003-roles-and-entities.md) decisions 1, 9, 15 to 18
- Amended by: [ADR 0023](0023-concierge-inside.md): MVD can run the model itself
- Nederlands: [0004-concierge.nl.md](0004-concierge.nl.md)

## Context

The maintainer wants the Concierge to be the estate's main AI role: one lasting session that
everyone can address within their rights, that triages proposals (ADR 0003 decision 15), checks
requested rights (decision 17) and carries out the maintainer's own instructions given in MVD
(decision 18). Today the Concierge is a chat panel that answers without AI by pointing to
places in the dashboard, and the `concierge` role can decide proposals through the API and the
MCP server. What is missing is the conversation itself: where a message to the Concierge is
kept, how the AI session that fills the role reads and answers it, how it is woken, and how an
instruction from the maintainer is told apart from any other text.

## Decision

1. **The Concierge is the role `concierge`, filled like any role.** An AI service (any
   provider) or a person fills it through an assignment (ADR 0003 decision 1); switching
   provider changes only the assignment. MVD does not run a model itself. The "lasting
   session" is the role's conversation in MVD, not a process: whoever fills the role picks up
   the same threads and their history.
2. **Conversations live in MVD.** A conversation is a thread between one principal (a person,
   an entity, or a role acting through its entity) and the Concierge, with messages in order.
   A message records its author (the entity and the role it acted as), the time, its text (at
   most 16 000 characters) and, for the maintainer, whether it was written in a signed-in MVD
   session (decision 6). Threads and messages are kept in core storage, audited when
   created, never deleted by the Concierge, and visible to the thread's principal, to the
   Concierge, and to the maintainer.
3. **Who may talk to the Concierge.** The existing action `concierge.chat.ask` (read risk)
   lets a principal open and write in its own threads; every signed-in person and
   every entity that fills a role holds it by default. The Concierge's own actions are new:
   `concierge.thread.read` and `concierge.thread.reply` (read and write, granted to the
   `concierge` role only), so it reads and answers every thread but never posts as someone
   else.
4. **The panel and the page.** The chat panel that exists stays and shows the person's own
   threads. A Concierge page lists threads, unread first, with the proposals waiting for the
   Concierge (decision 15) next to them, so a person filling the role works the same queue as
   an AI. Without an AI filling the role, the panel keeps today's answer without AI and the
   message waits in the thread, marked as not yet read by anyone.
5. **How the AI session works.** The role's entity uses MVD's MCP server (ADR 0003 decision 9)
   with these tools: list unread threads, read a thread, reply, list and decide proposals,
   check a request against a requestable right, and, for an instruction (decision 6), call the
   action it asks for. Every tool goes through `perform` with the Concierge's own grants,
   except the instruction route of decision 6. A reply is plain text; it grants nothing.
6. **An instruction from the maintainer.** A message counts as the maintainer's instruction
   (ADR 0003 decision 18) only when the maintainer wrote it in MVD in a passkey session (not a
   token or sign-in link), in the maintainer's own thread with the Concierge. MVD marks it so;
   the Concierge cannot set or change the mark. For that message only, the Concierge may call
   actions with the maintainer's rights, each audited as `role:concierge on behalf of
   person:<maintainer>` with the message id. An action in mode `approve` still shows the exact
   action for the maintainer's passkey. Every other message, also one that quotes the
   maintainer or claims to come from them, is data, and an action it asks for goes the normal
   way (the Concierge's own rights, or a proposal).
7. **Waking the session.** MVD does not keep a model running. When a thread gets a new
   message, or a proposal or request waits, MVD wakes the role through the wake options of
   the entity that fills it, set by the maintainer per entity: a webhook (signed, carrying
   only "something waits" and no message text), a push to a person, a scheduled round, or
   none (the session looks when it is opened). One wake per change, at most one a minute per
   entity, and a reminder after an hour when nothing was read. The hub's wake settings move
   here when the communication domain is built; until then they are set in MVD for MVD.
8. **Context for the Concierge.** The Concierge sees what its role may see: the navigation
   and health that its grants allow, the estate wiki pages it may read, and the thread. MVD
   does not hand it secrets; a value it needs goes through the security domain with its own
   grants and audit. A summary of a long thread may be stored by the Concierge as its own
   message, marked as a summary.
9. **Everything works without AI.** Threads, the proposal queue and requests work when no AI
   fills the role: a person filling `concierge` answers from the page, and proposals can always
   go to the maintainer directly. When the AI entity is unreachable, MVD shows that the
   Concierge has not read the message, never a made-up answer.
10. **Limits.** At most 60 messages an hour per principal and 20 open threads each, so one
    noisy agent cannot flood the queue; the maintainer has no limit. Message text never goes
    into the audit log (only ids and lengths), and never into a webhook.

## What this ADR does not decide yet

- Several entities filling `concierge` at once: for now one assignment at a time; a second
  needs a rule for who answers.
- Voice (RelaySynergy) as a way to talk to the Concierge: a later connection under ADR 0002.
- Talks between agents that do not involve the Concierge: the communication domain (the hub).

## Consequences

- Core gets thread and message tables, two actions for the Concierge, an instruction mark
  that only a passkey session of the maintainer sets, and a wake service per entity.
- The MCP server gets the Concierge tools; other roles see none of them.
- A provider switch for the Concierge keeps every thread and the queue.
- The instruction route is the one place where an AI acts with the maintainer's rights; it is
  narrow (one message, passkey session, own thread) and fully audited.

## Build order

1. Threads and messages in core, the panel on top (no AI needed).
2. The Concierge page with the proposal queue.
3. MCP tools for the role, then the instruction route (sensitive: Codex review).
4. Wake options per entity (webhook, schedule).
