# ADR 0023: The Concierge runs inside MVD

- Status: proposed, 22-12-2026. All four steps are built and off by default ([concierge](../domains/concierge.md))
- Builds on: [ADR 0003](0003-roles-and-entities.md) decision 18, [ADR 0004](0004-concierge.md),
  [ADR 0009](0009-concierge-watches.md), [ADR 0011](0011-one-product.md) decisions 7 and 8
- Amends: ADR 0004 decision 1 ("MVD does not run a model itself") and decision 8 (what it sees);
  from step 3 also ADR 0009 decision 3 (which changes wait for an approval)
- Nederlands: [0023-concierge-inside.nl.md](0023-concierge-inside.nl.md)

## Context

The maintainer wants the Concierge to be an AI inside MVD with full access to what MVD can do. So
far the role `concierge` waits for an agent outside: MVD wakes it, it signs in over MCP, reads the
queue and answers. That takes minutes, depends on another product's session, and leaves the cost
and the stop outside MVD.

An AI with many rights that also reads texts written by others is a target: a log line, a page or
a mail can hold words that look like an order. The limits below are therefore in code. The
instructions to the model only make it useful; no safety rests on them.

## Decision

1. **MVD runs the conversation with the model.** A loop in the server takes a message, asks the
   model, runs the tools it asks for through the same path as every caller (`run_tool`,
   `Core.perform`) and writes the answer in the thread. An agent outside, or a person, can still
   fill the role instead. Everything works without it.
2. **An agent of its own, that comes with MVD.** It works as one agent (`concierge`) that fills the
   role `concierge`. MVD makes both itself, with their rights, so choosing an AI and giving its key
   is all there is to do; while someone else works in the role, MVD gives it no rights by itself.
   The agent has no key, as it needs none. Who may issue keys and holds every
   right of the role could still make one, as for any agent; the audit log shows it. Ending the
   assignment ends its work at once. It works as that role only, whatever else the agent may do.
3. **Whose rights.** For what a person asks it uses that person's current rights
   (`Core.on_behalf`), within those of the role: every check asks both, on the same
   object. So nobody hears from the Concierge what they may not see, and the maintainer decides per
   right what the AI sees at all.
   For what it starts itself (step 3) it uses the rights of the role.
4. **Who asks.** Only a person's newest message in their own open thread, at most a day old and
   written in their own browser session. For looking something up a remembered device is enough,
   because that session may read the same; a change needs the strong sign-in of ADR 0004 decision
   6. A message sent with a token gets a fixed text. A message of another agent waits for whoever
   fills the role from outside.
5. **What it may do without asking** (steps 2 and 3):

   | Kind | A person asked for it | It starts by itself |
   | --- | --- | --- |
   | Read, notes, tasks, handing on | does it | does it |
   | A change inside MVD that can be undone | does it | does it and reports it |
   | What reaches outside (DNS, routes, publishing, mail for someone) | does it | asks first |
   | An action from a machine's own list | asks, with the exact action | asks first |
   | A free command on a server | asks, with the exact command | asks first |
   | Permanent deletion, access and rights, money | asks | asks |

   "Asks" is the existing approval: a person confirms the exact call with a strong sign-in. MVD
   keeps that call, runs it once after the approval without asking the model again, and tells the
   result. Risky actions always ask, also in the rows above: a public DNS record is one. How much it may start by
   itself is a setting, off by default: nothing, only tasks (every other change asks), or this table.
   By itself it sends no mail or notice yet.
6. **What never reaches the model.** The value of a secret (it may manage and use one without
   seeing it), conversations between others and private messages, files and their names,
   approvals, and the raw output of machine orders. It cannot use a person's own sign-in means and cannot decide an approval. A
   reading tool is offered only when the code names it, and a test fails for a new one that nobody
   decided about.
   MVD itself may hand on a message that was not read in time, as a task for who was named in it, in
   a conversation where a person turned that on. No model takes part: it looks at who was named and
   what was read, and a fixed pattern looks for a key or a token. The task holds no word of the message, and
   nothing the message says is carried out.
7. **What does reach the provider.** The person's conversation with the Concierge, their name, and
   what the tools give back: pages and proposals for them, registers, named values, tasks, cases,
   checks, incidents, routes, certificates, visitors as totals, services, roles, who has an account,
   settings (of a secret only whether it is there), the names and addresses of machines, DNS records including private ones, names
   in the vault, the decision log and the audit log. Also which pages of MVD the person can open. The
   provider keeps it for 30 days. Settings says so where it is turned on.
8. **Emergency stop.** One switch on the Concierge page and on the server's command line. It holds
   what waits and ends what runs, also an answer that is coming in. Whoever may stop can always
   stop; letting it go on is a risky action that a person decides.
9. **A limit on money that holds.** MVD sets aside the most a request can cost before it makes the
   request, and does not make it when the month would go over the limit. The real cost replaces
   that afterwards. When nobody knows the real cost, the whole amount stays counted. There is also
   a number of answers per hour and of requests per answer.
10. **Everything in the audit log.** Start and end of every answer with the model, the number of
    requests and the cost, and every tool with the message that caused it. Never a text.
11. **Provider and model.** Anthropic through its own SDK, to an address fixed in the code, with a
    key of its own in the vault. When its safety check declines a request, Anthropic may run it on
    another of its models. The model and the limit are settings; the proposed defaults are Claude
    Opus 5.6 and 100 dollars a month. The provider sits behind one small module, so another can be
    added.
12. **Nothing twice.** A message is taken once. After a crash the person gets a text and asks
    again; MVD never repeats the work by itself. A case or a task it takes up again, with what it changed on record.

## Steps

Each step is off until the maintainer turns it on.

1. **Talk.** It answers in the panel and on the page, and only reads. Settings, limit, stop, log.
2. **Do what a person asks**, along the table above. Orders on machines come in step 4.
3. **Pick up cases, tasks and requests by itself**, and hand on what belongs to another role. The
   other roles then stop following the same cases. It is not woken for a case its own work cleared,
   and looks at one subject at most three times a day, so it cannot keep itself busy. What it finds
   is a note on the case for everyone who may read cases, so it reads less than for a person.
   Its own tasks go the same way: a comment, and MVD closes the task or puts it on waiting. It does for a
   task only what everyone who wrote on it may do as well.
4. **A tool for every function** that has none yet. First the actions from a machine's own list. A
   machine takes orders from a role (ADR 0016), so here the role asks, within the rights of the
   person or of everyone who wrote on the task, and the machine's own policy must name the role. A
   person approves every order. The model gets the status and the exit code. Free commands stay
   out: without their output, which decision 6 keeps from the model, they are of no use to it.
   It can close cases (which can be opened again) and incidents.
   What the other pages do gets a tool made from the route of the page itself, so there is one set
   of checks. What gives access stays with a person: rights and keys
   are not there for it, and roles, people, services and settings it can read, not change.

## Alternatives

- **An agent outside, as today.** No key and no cost in MVD, but slow, and the stop and the limit
  are not MVD's. It stays possible.
- **A hosted agent service.** Less code, but the loop, the history and the tools' answers then
  live at the provider, and MVD would have to be reachable from there.
- **A subscription sign-in instead of a key.** Meant for the provider's own apps.

## Consequences

- MVD gets a dependency (the provider's SDK) and, once turned on, one address it connects to.
- What the tools give back leaves the estate. Who does not want that leaves it off or gives the
  role fewer rights.
- Way back: turn the provider off in Settings. The tables stay and hurt nothing.
