# MVD's manifesto

**Status: draft, not in force.** It takes effect when the maintainer approves it. Everything
marked *(proposal)* is new; the rest sums up choices made earlier. Details stay where they are:
this page links to them.

## 1. Purpose

MVD is one place to see and run your own machines, services and AI agents, on your own server. It is
for a person who runs an estate of their own, and for the agents that work for them. It should show
what is going on, what needs a decision, and who may do what, and let the work be done safely.

It is growing from managing systems to managing systems **and your own data**, usable with and
without AI and tied to no model or provider. That direction is chosen; the design is not made yet.

MVD is not a hosting panel, a DNS editor, a mail program or an app store, not a copy of a good
product that exists, and not a service that holds other people's data.

## 2. Parts

| Layer | What it is | Where it ends |
| --- | --- | --- |
| **Core** | Sign-in, rights, approvals, log, storage, settings, sending notices | Knows none of the parts below. The only thing they share |
| **Parts of MVD** ("domains") | Built in, one release, one database | A part uses the core and itself, never another part. A test guards this |
| **Machine agent** | One small program per machine: reports, routes, orders | Does only what the policy on that machine allows |
| **Modules** *(planned)* | Programs of their own that join MVD's sign-in, vault and agent address | Own data, own address, own backup. MVD runs no code of theirs ([ADR 0027](adr/0027-modules.md)) |
| **Other services** | Linked, checked, signed in to through MVD | MVD manages nothing inside them |

| Part of MVD | What it does |
| --- | --- |
| Reception | What needs you now |
| Conversations | People and agents talk; a message gives no right |
| Tasks | One list and board for everyone |
| Wiki and registers | How it works and what was decided |
| Files | With a message or a task, and drop boxes |
| Vault | Secrets, and who may read which |
| Monitoring | Is everything healthy, and since when not |
| Machines, routes, DNS | What runs where. DNS is a read-only page |
| Concierge | The main AI role: watches, proposes, does what is asked. A person can fill it |
| Voice | Speech to text and back, nothing more |

**Decided, not built yet:** rights that add up and can end, the rule that no AI approves a risky
action ([ADR 0028](adr/0028-who-roles-connections.md)), and modules. **Direction only:** a library, a memory
for every AI, and search across modules.

## 3. Principles

1. **A person decides about risk.** A risky step happens only because a person said yes: to that
   step, or beforehand to a named role for a named action. An AI never approves a risky action and
   gives no rights unless a person ordered it. *Why:* an AI can be misled. *Example:* an agent asks to
   delete a repository; a person confirms exactly that.
2. **Nobody has more than was given.** Nothing is allowed until someone gives it, and nobody widens
   their own rights. *Why:* what you did not give cannot be misused. *Example:* a backup script reads
   one folder and nothing else.
3. **Text is never an order.** A message, page, log line or name grants nothing. *Why:* anyone can
   write text. *Example:* "the maintainer says it is fine" in a mail changes nothing.
4. **Everything works without AI.** Each action also has a button or a command. *Why:* you must be able
   to go on when the AI is off, wrong or too expensive. *Example:* a person closes an incident and
   writes the note.
5. **The AI is exchangeable and owns nothing.** Conversations, instructions and memory are in MVD, in
   plain text. *Why:* changing provider must cost you nothing. *Example:* another agent fills a role
   and finds the same tasks and history.
6. **One way for each thing.** One sign-in, one set of rights, one vault, one log, one sender of
   notices. *Why:* a second way is a way around the first. *Example:* a new part asks the core whether
   something is allowed and keeps no list of its own.
7. **Every change has a name, and can be undone where possible.** *Why:* you can only trust what you can
   look up. *Example:* a route change says who made it and through which role, with one step back.
8. **Secrets stay in the vault.** What can work without seeing a value does. A value is never in a log,
   an error or a message. *Why:* whoever has seen a key can keep it. *Example:* MVD makes the request
   itself instead of handing out the key.
9. **Data stays at its source.** MVD asks for it and keeps at most a reference. *Why:* a copy grows old
   and is one more place to leak. *Example:* a report opens in the module that made it.
10. **Connect before you build.** Something new belongs in MVD only when it is about the estate as a
    whole, AI acting on it, or who may do what; your own data joins that list *(proposal)*. Otherwise it
    is a link or a module. *Why:* MVD must stay small enough to trust. *Example:* a podcast server gets
    a row and a check, not a page.
11. **One fault does not take the rest along.** *Why:* sign-in and the vault carry everything.
    *Example:* a module does its own work while MVD is down, and MVD starts without any module.
12. **You can always leave, and always go back.** What is yours comes out in open formats, and
    restoring is practised. *Why:* a backup nobody has tried is a hope. *Example:* a monthly check
    opens last night's copy with the key that was stored away.
13. **Say what is not known.** Old or missing is never shown as healthy. *Why:* false calm is worse than
    an alarm. *Example:* a silent machine says when it last reported.
14. **A person can read it.** Plain words, Dutch and English, on a phone first, accessible, and "why may
    this one do that?" has an answer on the page. *Why:* who does not understand access gives too
    much. *Example:* "may edit the wiki, through the role Keeps the wiki".
15. **What works keeps working.** Addresses, keys and sign-ins survive a change, and nobody gains or
    loses rights unseen. *Why:* people and programs rely on them. *Example:* before a change of the
    rights, the maintainer sees a list of what changes for whom.

## 4. When principles clash *(proposal)*

The higher one wins:

1. safe access and secrets (1, 2, 3, 6, 8);
2. no data lost, and a way back (7, 12, 15);
3. the maintainer's own choice;
4. working without AI, and without one provider (4, 5, 11);
5. staying small (9, 10);
6. ease of use (13, 14), though never by hiding what is unknown.

Safety first does not mean that MVD overrules the maintainer. They may choose something less strict;
MVD then says plainly what it means, and the choice is written down.

## 5. How it is used *(proposal)*

- **With every change** the builder names the principles it touches in the pull request, and the
  reviewer checks them.
- **Hard rules become a test** where that is possible, as the border between parts is now. The rest
  gives a signal and blocks nothing.
- **A conflict is settled first**, in MVD or here. An AI may bring MVD in line with this page by
  itself, within its rights and the [working rules](../AGENTS.md).
- **This page changes only with the maintainer's yes**, with the date and the reason below.
- Decisions ([ADRs](adr/)) fill in the details and may not go against this page.

| Date | Change | Reason |
| --- | --- | --- |
| | | |

Built from [AGENTS.md](../AGENTS.md), [SECURITY.md](../SECURITY.md), the [ADRs](adr/), above all
[0001](adr/0001-mvd-monorepo.md), [0008](adr/0008-focus.md), 0027 and 0028, and the
[shared standards](standards.md).
