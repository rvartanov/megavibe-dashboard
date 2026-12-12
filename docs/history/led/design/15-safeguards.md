# 15 Safeguards across domains

[Back to the design index](README.md)

Written on 5 December 2026 after the second independent review ([10](10-review.md#second-review-5-december-2026)). That review found that documents 11 to 14 promised more than they backed with mechanisms. This page supplies the mechanisms. **Where this page and 11, 12, 13 or 14 disagree, this page decides.**

This page was itself reviewed the same day ([third review](10-review.md#third-review-5-december-2026)); its fifteen findings are worked into the sections below and into section 13.

## 1. Three things that were mixed up

"Owner" meant three things. They are now separate, and none implies another.

| Concept | What it is | Who can hold it | What it gives |
|---|---|---|---|
| **Account role** ([02](02-identity-access.md)) | Estate administrator, operator, viewer | People | Rights in the policy table. The administrator's "everything" excludes other people's Memory spaces |
| **Space ownership** | A person's own space in Memory, and what they put in a shared space | People | The only way to read that space. Cannot be granted by an administrator, only by the person |
| **Responsibility** on a thing: accountable, steward, follower | Who decides, who keeps it working, who wants to know | Accountable: a person. Steward and follower: a person or an agent | **Nothing.** No access, no approval authority. It only says where a signal is sent |

The thing-level role called "owner" in [12](12-inventory.md) is renamed **accountable / verantwoordelijke**. Approvals always follow the policy table: an agent never approves.

**Access is checked before anything is shown or sent.** Routing, search results, counts, roll-ups, snippets, digests and the event stream each pass the same check: may this person or token read this thing, and this space? A steward who lost access gets nothing. If nobody who may read the thing is left to route to, the estate administrator receives a notice without content ("a signal in a private space has no recipient") and the signal stays open.

**Who may open and read a Memory space.** `led-memory` enforces this table; the gateway only asks.

| Who | Own space | Shared space | Another person's space |
|---|---|---|---|
| The space's owner | Opens it with a fresh passkey confirmation, for a limited time | Each member opens it for themselves with their own passkey. One member opening it does not open it for another | Never. An invitation does not exist for a personal space: what is to be shared is put in a shared space |
| A member who leaves a shared space | — | Loses access at once (an epoch, as for tokens in [02](02-identity-access.md#tokens)). What they put there leaves with them unless they hand it over, item by item | — |
| An agent | Only through a grant its owner issued with a passkey: named collections or topics, a budget, an end date. The grant works while the space is closed; that is its purpose and it is shown as a standing exposure in Security and privacy | Needs a grant from every member whose items it would read | Never |
| The estate administrator | As any person, for their own space only | As a member, if they are one | Never, also not for repair. Repair works on encrypted or unopened data only |

Withdrawing a grant or closing a space takes effect in the worker at once, also for a request already queued.

Signals about things in Memory need a Memory scope; `estate:read` does not reach them. In lists and notifications such a signal shows a neutral title ("A document expires on 3 March") until it is opened by someone who may read it.

## 2. Actions are classed by what they cause

The risk class of an action is the class of its **effects**, not of its name.

- A scene or automation has the highest class of anything it can set. A scene that unlocks a door is high, whatever it is called.
- Switching an automation on or off has the class of what the automation does. Switching off the one that arms the alarm is high.
- If the effects cannot be read (a script, a nested automation the adapter cannot expand), LED does not run it. It links to the home system.
- An approval is bound to a digest of the **whole expanded set of effects** that was shown: the scene, every automation it starts and everything those set. The executing worker expands and compares again at the moment of running. Any difference voids the approval.
- **Direction matters for the house**: making it more closed (lock, close, arm) is medium; making it more open (unlock, open, disarm) is high, a person with a passkey only.
- A route roll-back has the class of the state it restores: back to public is high, like publishing.
- Running a pipeline again is low only when a person declared, for that pipeline, that it has no deploy, publish, delete or spending step. With such a step it is high. **Undeclared is not run from LED**: the page links to the system that owns the pipeline, as for a script.
- Narrowing an agent's scopes or limits is low. Widening is not an edit: it is a new grant, by a person, with a passkey.
- An action is either reversible, with its undo stated, or **declared irreversible**: then it is high and a person confirms it. Forgetting is the main example.

The complete action catalogue is [policy/actions.yaml](policy/actions.yaml), explained in [16](16-action-catalogue.md): for each action its effects, class, executor, approver, what an approval is bound to, and its undo. It is a deliverable of phase 0 and the single source: in phase 1 the permission checks and their tests are generated from this same file, not written again. Where [12](12-inventory.md) and the catalogue differ, the catalogue decides.

## 3. Memory has its own guard

The vault is safe from a broken web application because another process decides. Memory gets the same shape.

- A worker **`led-memory`** is the only process that can read the archive's catalogue, pages and search. It holds the grants for Memory, as the vault does for secrets ([01](01-architecture.md#process-layout)).
- **Opening a space** is a fresh passkey confirmation by its owner, verified by the worker itself, valid for a limited time. The gateway cannot open a space on its own.
- **Read budgets** are kept by the worker and counted **per reader and per space**, added up over all of that reader's sessions and tokens, so more sessions or a new token buy nothing. A search counts the passages it returns; a summary counts the items it was built from. The defaults, to be confirmed with measurements at the Memory gate: per day a person may read 500 items or 2 percent of the space, whichever is more; an agent grant 100 items or 0.5 percent. Reaching a budget raises a signal and stops further reads until the space's owner confirms with a passkey. The promise is bounded and stated as such: copying a large space takes weeks and is signalled on the first day; a space smaller than the daily budget can be read in a day, and there the signal and the logbook are the protection, not the budget.
- **What is made from Memory stays with the worker.** A chat message, a note, a summary, a search index entry or a signal that contains Memory content is stored by `led-memory`, not in the gateway's database. The gateway keeps a reference and the neutral title. The content is shown only while the reader's space is open, and is gone from the gateway's view when it closes or LED restarts.
- **Agents** hold a Memory grant issued by the worker for named collections or topics, with a budget and an end date. They ask; the worker returns passages with their source.
- **What a compromised gateway can still do**, stated plainly: while a person has their space open, it can read as that person, within the budget. It cannot open a space, raise a budget, read another person's space or read at rest.

Until `led-memory` exists, a collection is an ordinary thing in the register with four facts from the job that fetches it: a name the owner typed, freshness, size and item count. These are class personal and shown to that owner only. No content, no file names, no senders.

## 4. Data classes travel with the data

- **The most restrictive rule wins**, in this order: space, collection, room, thing, field. A wider permission lower down never overrides a ban higher up.
- **Derived content inherits.** A passage, a summary, a chat message, an agent's note or a signal built from intimate data is intimate.
- **The label cannot be swapped.** Classed content never travels to `led-egress` as loose text with a label next to it. The producing worker keeps the content and hands out a **reference**; `led-egress` fetches the content by that reference from the worker and reads class and sources there. Text that arrives without a reference is treated as written by the caller and gets the class of the conversation it belongs to. A gateway or model loop that was taken over can therefore not send intimate text under a milder label.
- **`led-egress` keeps the class of each conversation**, not the gateway and not the concierge process. Starting a new conversation with text carried over from an old one does not help: carried text keeps its references, and loose text pasted by a person is that person's own act, recorded as such.
- **A conversation is as restricted as the most restricted thing it has read.** Once the Concierge reads intimate data, the rest of that conversation may only go to a destination allowed for intimate data. A fallback model is checked again; there is no silent fallback to a wider provider.
- **A local model is not a free pass.** It runs with the asker's rights and only on the spaces the asker has open. Its prompts and answers are kept under the same class.
- **Other people's data.** A collection is assumed to contain other people's data unless the owner marked it as free of it. Collections that contain it (mail, messages, photos, contacts) cannot be opened to a provider outside the estate at all. The per-collection exception in [11](11-domains.md#the-memory-domain-in-short) applies only to collections marked free of it.
- **Defaults hang on the domain, not on the group.** Each domain declares a default class and a default for providers outside the estate: Memory intimate and closed, House personal and closed, Lounge personal and closed, the Estate domains private and open to the providers the owner connected. The two groups in [11](11-domains.md#two-groups) are headings only. A thing or a field can be stricter than its domain (an address on a host, the private papers of a renovation project) and then the strictest rule wins as above. A view never changes a class: a Private thing shown through a view domain keeps its own.
- **An exception is a recorded decision**: one collection or topic, one provider, an end date, by the space's owner with a passkey. It can never lift the ban on other people's data.
- The same rules hold for House (presence, cameras) and are available to every domain.

## 5. Forgetting is a protocol

- **Lineage.** Every derived fact, index entry, memory-bank entry, page excerpt and agent note records the items it came from.
- **Each adapter declares** what it can delete: the original, its own index, nothing (an outside service).
- **Before confirming**, the person sees the scope: the item, what was derived from it, where copies are, and what LED cannot remove.
- **Forgetting has an undo window, because mistakes happen.** Decided on 5 December 2026: "sometimes you forget something by accident, that is why you make backups." Forgetting is two steps:
  1. **Forgotten**: at once the item and everything derived from it disappear from every view, search, index, agent and provider, and the barrier below applies. The originals are sealed inside `led-memory` and kept for the **undo window**: 30 days by default, set by the space's owner between 0 and 90 days. Within the window the space's owner can bring it back with a passkey; it returns exactly as it was, with its derived items.
  2. **Removed**: when the window ends, the durable job below deletes for good. A person who wants it gone at once chooses "remove now", a separate confirmation.
- **A durable job** carries out the deletion, retries, and ends per store in one of three outcomes: removed and checked; remains until a named date (a backup that expires); not removable here (a copy held by an outside service, with where to ask).
- **A ledger of forgotten items** stops them returning **unasked** through a re-import, a re-index or a restore. It holds no content: per item the source, the source's own identifier and a keyed digest of the content, so the same item is recognised when it comes back under a new identifier.
- **Bringing back from a backup is the owner's choice.** After the window, a backup that still holds the item is the way back. Restoring never brings a forgotten item back silently, but the restore screen lists the forgotten items the backup contains, and the space's owner can pick items to bring back, each with a passkey. That writes a "brought back" entry in the ledger; the item is then a normal item again. The same choice exists for a single item without restoring the whole estate.
- **The ledger does not roll back.** It is append-only (forgotten, removed, brought back), is written into every backup, and each addition is also copied to the outside place where the audit checkpoints go ([01](01-architecture.md#storage)). A restore takes the union of the ledger in the backup and the newest one it can reach, and applies it before LED serves anything. The limit is stated: restoring an old backup on a machine that can reach no newer ledger brings back what was forgotten after that backup; LED says so before the restore starts.
- **A barrier during deletion.** The ledger entry is written first. From that moment imports, indexing and derivation refuse the item, so nothing new is made from it while the job runs.
- Replaced versions of a fact go with it. A switched-off module's data is still forgotten.
- Chat histories and agent notes that quoted the item are covered through lineage; where an agent's own memory lies outside LED, the outcome says so.

## 6. A signal does not give orders

- A signal sent to an agent steward arrives as a task that is **for information or for a draft**. It carries who raised it and from which source.
- An agent acts on a signal without a person only under a **standing rule the owner approved**, which binds: the source, the condition, the thing, the one typed action, and its limits. This is the same list the Concierge's autonomous mode uses ([04](04-concierge.md#modes)); there is one list, not two.
- Policy is checked again when the agent claims the task and when the action runs. A source that may raise signals gains no power to start work.
- Text inside a signal is data, never an instruction.

## 7. Safety signals

Smoke, water, gas, alarm, and any signal a module registers as **safety** (a registration the core reviews) form a fixed category:

- Opens on the first event. No waiting for a second failing check.
- Severity 1, as a floor. Importance, overrides and thresholds cannot lower it.
- Not held by quiet hours, mutes, maintenance windows or the storm guard, and never grouped under another signal.
- Shown above everything in Reception, also above requests.
- Acknowledging says "seen", it does not stop escalation. Escalation continues on its timer until the source reports clear or a signed-in person records what was done. An agent cannot close a safety signal. Default timers, adjustable only downwards: the first recipient at once, the next after 2 minutes without acknowledgement, everyone on the list after 5, then again every 10.
- **A lost event is found by asking.** A safety source is never trusted to push only: its adapter also reads the current state at least once a minute and compares. An alarm state found that way opens the signal as if the event had arrived.
- If the source goes silent while a safety signal is open, that is shown as "unknown, last state: alarm", not as resolved.
- Tested at the House reading gate and at every release after it, each with a pass line: a lost event is signalled within 90 seconds; a source that stops answering shows "unknown" within 3 minutes and escalates as severity 1 if a signal was open; with one channel down the next channel is used within 2 minutes and the failure is itself shown.

LED remains a second route. The devices and the home system keep their own alarms.

## 8. Modules, stated more exactly

- A module is classed on two axes: **what it can change** (nothing, through typed actions, system rights) and **what data it can read** (public or private; personal; intimate; secret). A module that reads **intimate data, or personal data about the household** (presence, cameras, locks, energy patterns) is not a "display module" however little it changes: it needs a worker boundary of its own or runs inside `led-memory`. So House has a worker from its first page. Personal data that a person makes inside LED itself (what they read or listened to in Lounge, their labels, their settings) is kept like account data in the core, under class personal, closed to outside providers; the public feeds a Lounge module fetches are public. Such a module may be a display module.
- "Modules talk only through the core's service layer" is about module-to-module calls. The direct protocols between a client and a worker (the vault's listener, Memory's opening of a space) stand as designed in [01](01-architecture.md).
- **Switching a module off** stops its workers, jobs and subscriptions, revokes the credentials and grants issued for it, and settles queued operations one by one as cancelled, completed or **needs checking** (the outcome of [01](01-architecture.md#process-layout) when a worker cannot tell; it is shown as a signal until a person settles it), never left hanging. Forgetting keeps working for a module that is off: the forgetting job starts that module's worker for the deletion only, with no other command accepted. Its data is kept, stays under its data class, and remains subject to forgetting.
- Whether an action is high, whether a signal is safety, and what data class a module has are set at a **registration gate in the core** that a person confirms. A module's own description is a request, not a fact.

## 9. Where things live: the hard cases

One identity per registered thing, and kinds carry their module's name, so two modules can each have an "item" without confusion (Memory's is renamed **record**).

When one real-world thing serves two purposes, it is **two things with a link**, each with its own access rules. Rights are never merged through a link.

| Case | Decision |
|---|---|
| A document that is both a personal record and a runbook | Two things: the record in Memory, the runbook in Knowledge and records. The runbook **links** to the record; it does not quote it. Text a person copies over by hand is new text of their own. The link shows the record only to someone who may open that space |
| A person | Three linked things: the account (Security and privacy), the profile (Memory), and for others the contact (Memory) |
| A household project (a renovation) | A project in Studio, with a label. Its private papers are records in Memory |
| "Remind me" | A request in Reception, about whatever thing it concerns. Not a thing of its own |
| A subscription or contract that is not for AI or hosting (insurance, energy, streaming) | A record in Memory with an end date. Hosting and software subscriptions: Infrastructure. Model subscriptions: AI |
| A note made while reading an article | Stays in Lounge. Saving it to Memory is an explicit act that makes a new record |
| A scheduled job that calls a model | AI. Every other scheduled job: Infrastructure |
| Where something is (L13) | An optional fact on any thing. A home address or a room with a person in it is personal data. Location never decides the domain or who may act |

## 10. Daily use on a phone: flows that must pass

Search is in the header on every screen size; [06](06-interface.md) is corrected. These flows are acceptance tests, in both languages, on the supported phones:

1. **A notification is tapped while the session has expired.** After sign-in the person lands on the signal, not on the front page.
2. **The phone is not on the private network.** The page says so in one sentence and what to do. No endless spinner.
3. **An approval is interrupted** (the phone locks, the connection drops). On return the page shows one of: not carried out, carried out, needs checking. The operation's identifier makes this certain ([01](01-architecture.md)).
4. **A double tap** on an action runs it once.
5. **An alert arrives but LED cannot be reached.** The notification says as much as the person chose for it (below), always at least the domain, how bad and since when.
6. **What the phone shows is the person's choice.** Decided on 5 December 2026: "what the phone says I want to be able to decide, so options are important." Each person sets, per domain and per channel, one of three levels:
   - **Neutral**: domain, how bad, since when. "House: act now".
   - **Which thing**: adds the thing's name. "House: front door, act now".
   - **Full**: adds what is wrong. "House: the front door is unlocked".
   The defaults are full for things of class public or private, and neutral for personal and intimate things and everything in House. Choosing a more open level shows, once and in plain words, what it means: anyone who holds the locked phone can read it, and the text passes through the push service of the phone's maker or the channel. Making it more open for a personal, intimate or House domain asks for a passkey; making it quieter never does. Where a channel can hide text until the phone is unlocked, the person can choose a separate level for the lock screen. Safety signals always say at least that it is a safety alarm and in which domain, whatever level is chosen.

**Supported phones**: the current and the previous major version of Safari on iOS and of Chrome on Android, at 320 and 390 pixels wide. The flows are tested there with the phone locked, unlocked and offline.

## 11. Lessons from the landscape, after review

This replaces the status column in [14](14-landscape.md#what-changes-in-the-design).

| # | Lesson | Decision |
|---|---|---|
| L2 | Data policy per thing or room | **Changed**: the precedence and inheritance rules of section 4 |
| L3 | `led.yaml` per repository | **Changed**: a suggestion only. Schema-checked, shown with its source and as a difference, accepted by a person. It can never set a steward, a grant, a destination or a check by itself |
| L4 | Scorecards | **Changed**: a few checks per kind, each with "does not apply", each naming who can fix it |
| L5 | Read from existing monitors | **Adopted**, with source authority, freshness and handling of doubles as in [03](03-modules.md#observations) |
| L6 | Discovery from container labels | **Changed**: discovered things are staged. No probing, routing or tasks until a person accepts |
| L7 | ntfy as first push channel | **Changed**: a candidate. Chosen only after delivery tests, private topics with their own access, and the lock-screen rule of section 10 |
| L8 | Intended next to observed state | **Changed**: intent is versioned and approved by the owner. LED reports the difference and never repairs it by itself |
| L9 | A check from outside | **Adopted**: from a place that does not fail together with the estate, for targets the owner approved. It never implies making something public |
| L10 | A status view for others | **Deferred** until audience and fields are specified |
| L11 | "Sign in with LED" | **Out of this design.** A separate proposal later, with its own threat model |
| L12 | Own routing or an existing gateway | **Changed**: any gateway must meet the same rules for destination, retention, credentials and data class on every route behind it, or it is not used |
| L13 | Location | **Adopted** as in section 9 |

## 12. Gates for Memory and House

Added to the roadmap ([07](07-migration-roadmap.md#gates-for-memory-and-house)). Each is passed separately, with its threat-model checks and policy tests, before real data or real control is connected.

| Gate | Passes when |
|---|---|
| **House, reading** | Presence and camera states are classed and withheld from providers; safety signals pass the tests of section 7 |
| **House, controls** | Effects are read for every scene and automation offered; unknown effects are refused; opening actions need a passkey verified by the executing worker; the Concierge cannot reach them in any mode |
| **Memory, reading** | `led-memory` enforces opening and budgets; a test with a taken-over gateway reads no closed space; one owner cannot read another's space, also through search, counts and the Concierge |
| **Memory, agents** | Grants per collection with budget; labels reach `led-egress`; a conversation that read intimate data cannot reach a provider that is not allowed |
| **Memory, forgetting** | A forgotten record is gone from archive, indexes, banks and notes, does not return after re-import or restore, and the outcome per store is truthful |

## 13. Where each promise is proven

Promises on this page that sections 10 and 12 do not already tie to a gate. Every test uses the synthetic estate.

| Promise | Enforced by | Gate | Passes when |
|---|---|---|---|
| Access is checked before routing, search, counts, digests and events (§1) | gateway policy function | Phase 1, and again in every phase that adds a kind | A viewer without a scope gets no row, no count and no event for a thing they may not read |
| Classes follow effects; approval bound to the expanded effects (§2) | policy file and the executing worker | Phase 1 for the generated tests; each powered module's own gate for its actions | Every catalogue row has a passing and a refusing test; a change after approval voids it |
| Collection facts before `led-memory` (§3) | register, class personal | Phase 2 | Another person and a token with `estate:read` see no collection |
| Space matrix, budgets, derived content with the worker (§1, §3) | `led-memory` | Memory, reading | Each cell of the matrix has a test; budgets hold over several sessions and a rotated token; after closing and after a restart the gateway returns no Memory content |
| References, conversation class (§4) | `led-egress` and the producing worker | Phase 4 for private data; Memory, agents for intimate | Swapping a label, replaying a reference and carrying text to a new conversation all fail closed |
| Domain defaults and stricter fields (§4) | policy file | Phase 4 | A personal field on an Estate thing does not reach a provider |
| Undo window, ledger, barrier, restore (§5) | `led-memory`, forgetting job and `led restore` | Memory, forgetting | A forgotten item comes back whole within the window; after the window it is gone from every store; each unasked return route (re-import under a new identifier, re-index, restore of an older backup with a newer ledger, an import during deletion) leaves it gone; bringing it back from a backup on purpose works and is in the ledger |
| Standing rules for signals (§6) | policy function | Phase 7 | A signal without a rule starts nothing; a rule runs its one action within its limits |
| Safety signals (§7) | signal engine, House adapter | Phase 1 for the category and its floor; House, reading for the timings | The pass lines of section 7 |
| Module classes, registration gate, switch-off (§8) | core | Phase 1 for the contract; each module's gate | A module cannot register a class by itself; switching off leaves no credential valid and no operation without an outcome |
| Lessons L3, L6, L8, L9 (§11) | register | Phase 2 | A repository file, a container label or an intended-state file changes nothing until a person accepts |
| Phone flows (§10) | interface and `led-egress` | Phase 1 for all six, with the first channel ([phase 1 plan](../plan/phase-1.md), P4) | On the supported phones, both languages; each of the three levels shows exactly its own content, locked and unlocked |

**Memory and House each get their own detailed design before building starts**: stores, protocols, numbers and the adapter to the system they read from, reviewed independently, as the vault's design was. This page fixes what they must guarantee; it does not replace that design.
