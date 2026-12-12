# 11 Domains and modules

[Back to the design index](README.md)

Added on 5 December 2026, after a request for a well-thought-out way to organise LED: by **domain**, so that personal things such as news and podcasts can join later, and so that everything is modular, easy to change, adjust and extend. A rule was also set that outranks every feature: **LED is the base that still stands when AI is unavailable.** Everything can be found and changed there by hand.

This page replaces the five fixed homes of the first draft ([06](06-interface.md#the-shell)). The pages those homes held all still exist; they now live in domains.

> Reviewed on 5 December 2026. [15 Safeguards](15-safeguards.md) supplies the mechanisms behind this page and decides where the two disagree.

## The words

| Word (EN / NL) | Meaning | Example |
|---|---|---|
| **Estate / Estate** | Everything of one owner | "My estate" |
| **Domain / Domein** | A top-level area of the owner's world. A short, stable list | Infrastructure |
| **Module / Module** | A building block that can be switched on or off. It brings pages, kinds of things, adapters, actions and tools | Vault, Routes, Podcasts |
| **Thing / Ding** (in code: resource) | Anything registered in LED. Has one kind, one page, one home domain | A server, an agent, a certificate, a podcast |
| **Kind / Soort** | What sort of thing it is. Decides its home domain | host, model, repository |
| **Label / Label** | A free word the owner sticks on things, across domains | "running club", "client X" |
| **View / Weergave** | A saved search or filter, possibly across domains | "Everything that expires this month" |
| **Source, observation, action** | As in [03](03-modules.md) | |

One clash is settled by rule: an internet domain is always called a **domain name / domeinnaam**. "Domain" alone always means an area of LED.

## The domains

A domain answers one question the owner asks. A thing has exactly one home domain, decided by its kind, so there is never doubt where to look or two places that disagree.

| Domain | The owner's question | What lives here (modules) |
|---|---|---|
| **Reception / Receptie** | What needs me, and is anything wrong? | Not a domain but the front desk in front of all of them: needs you, approvals, incidents, briefing, search, views |
| **Infrastructure / Infrastructuur** | What do I run, where, and is it healthy? | Hardware, network, routes with domain names and certificates (Laddy), running services and apps, scheduled jobs, storage and backups |
| **AI / AI** | Who works for me, on what, with which models, at what cost? | Agents, tasks and threads (the Hub), providers, models and local runtimes, usage and cost, MCP servers, the Concierge and its settings |
| **Studio / Studio** | What are we making, and how far is it? | Projects, repositories and CI, releases and versions, the design system and artwork, product ideas and roadmaps. MegaVibe's workshop |
| **Security and privacy / Beveiliging en privacy** | Who can reach what, what is exposed, and what leaves my estate? | The Vault, access (people, passkeys, tokens, the weekly review), exposure (everything reachable from outside, in one list), privacy (which data may go to which provider, retention, what was sent), security posture (updates, things that expire, open findings) |
| **Knowledge and records / Kennis en logboek** | How does this work, why did we decide that, and what happened? | The handbook and documentation, runbooks, decisions, notes, the logbook (one record of who did what, including the audit trail), logs of services |
| **Memory / Geheugen** | What is known about me and my life, and where is it? | The personal database of the owner or owners: profiles, facts, people and places, a timeline, topic pages (a personal wiki), and the collections they come from (mail, photos, documents, messages, exports). Read from the personal archive the owner already keeps |
| **House / Huis** | What is my house doing, and is it safe, comfortable and frugal? | Home automation: rooms, devices and sensors, automations and scenes, energy. Read from the home-automation system the owner already runs; LED does not replace it |
| **Lounge / Lounge** | What do I read, watch and listen to? | News, podcasts, reading list, and whatever leisure module comes next |

Nine names, eight domains plus Reception. House was added on 5 December 2026 when the question came up whether home automation is a domain. It is: it answers a question none of the others answer, it has its own kinds of things (a room, a scene), its own stewards and its own risks (a door lock is not a web service).

Memory was added the same day, when a domain for the personal database was asked for: everything about the owner or owners, "a kind of mega memory and wiki". It differs from its neighbours by its question. **Knowledge and records** is about the estate: how things work and what happened to them. **Lounge** is what the owner reads and listens to. It was called Personal until it was renamed on 5 December 2026, because Memory is personal too; "personal" now only names a data class. **Memory** is about the people themselves.

**A naming rule.** The domain is called **House**, never "Home", because "home domain" already means the one domain a thing lives in. In Dutch there is no clash: Huis and thuisdomein. The list can grow (a domain is a small description file, not code), but slowly: a new domain is justified only when things keep arriving that answer none of the existing questions. More detail belongs in modules and labels, not in more domains.

### Two groups

Decided on 5 December 2026, to keep eight domains easy to oversee. Reception stands in front of both.

| Group | Domains | In a word |
|---|---|---|
| **Estate / Estate** (what I manage) | Infrastructure | it runs |
| | AI | it works for me |
| | Studio | we make it |
| | Security and privacy | who may do what |
| | Knowledge and records | how it works, what happened |
| **Private / Privé** (my life) | Memory | about me |
| | House | where I live |
| | Lounge | what I read and listen to |

The groups are headings in the "All" list and dividers in the wide bar. They are not a level in the model and no rule hangs on them: a thing belongs to a domain, never to a group. What the three Private domains share is that each declares itself closed to model providers outside the estate unless the owner opens it. That default belongs to the domain and travels with the thing, also when it is shown through a view ([15](15-safeguards.md#4-data-classes-travel-with-the-data)).

### Two sorts of domain

This is what keeps domains from overlapping.

Every kind of thing has exactly one home domain. The list of kinds with their home is [12 Inventory](12-inventory.md); that list decides.

- A **thing domain / dingdomein** is where most things live: Infrastructure, AI, Studio, Memory, House, Lounge.
- A **view domain / kijkdomein** looks across all things with one question. There are two:
  - **Security and privacy** asks of every thing: who can reach it, what is exposed, what expires?
  - **Knowledge and records** asks of every thing: what is written about it, and what happened to it?

A view domain shows things that live elsewhere, as lists that link to the thing's own page. A certificate lives in Infrastructure and is managed there; Security and privacy shows the same certificate under "expires soon". It is not a copy and not a second place: it is a second way of looking.

A view domain is also the home of a short, fixed list of kinds that belong nowhere else. For those kinds it works like a thing domain: they are managed there.

| View domain | Owns | Shows from everywhere |
|---|---|---|
| Security and privacy | The vault and its entries; access (people, passkeys, tokens, grants); data policies | Exposure, things that expire, findings, updates pending, backups and restore tests |
| Knowledge and records | The handbook, runbooks, decisions, notes; the logbook | The documents, log and history of every thing |

What this gives:

- **A new kind needs one choice**: in which thing domain does it live? Both views then work for it without extra design.
- The question "is this Security or Infrastructure?" disappears. Unless its kind is in the short list above, a thing lives in a thing domain and Security looks at it.
- A view never shows more than the person may read in the thing's own domain. A view domain gives no access of its own.
- A new view domain (for example "Costs") can be added later the same way, without moving a single thing.

### Where does it go? The test cases

The division was checked against the awkward cases. Each has one home and links to its neighbours.

| Thing | Home | Why, and where it also shows up as a link |
|---|---|---|
| A running app | Infrastructure | It runs. Its page links to its project in Studio and its runbook in Knowledge |
| The app's repository | Studio | It is being made there. Links to the running service |
| A certificate, a domain name, a route | Infrastructure | Part of how things are reached. Exposure in Security lists the public ones by link |
| An API key | Security and privacy | A secret. The service that uses it shows "uses 1 secret", never the value |
| A token for an agent | Security and privacy | Access. The agent's page in AI links to it |
| An agent | AI | Its tokens are in Security, its work in Studio projects, by link |
| A model subscription and its cost | AI | Cost of AI is an AI question |
| The audit trail | Knowledge and records (logbook) | One record of what happened. Security opens the same logbook with a filter |
| A service's log | Knowledge and records | Opened from the service's page |
| A runbook | Knowledge and records | Linked from every incident and thing it covers |
| A backup | Infrastructure | Restore tests appear in the Security posture by link |
| A smart-home device (lamp, sensor, thermostat, lock) | House | It belongs to the house, not to the computing estate |
| The home-automation system itself | House (as "home hub") | The service and the computer it runs on are in Infrastructure, by link |
| A router, switch or access point | Infrastructure | It carries the network, also when it stands in the living room |
| The energy meter, solar panels, a car charger | House | Energy is a house question. A UPS stays in Infrastructure |
| A camera, an alarm | House | Images stay in the home system; LED shows state and links. Security and privacy lists them under exposure when reachable from outside |
| The design system | Studio | Linked from every product that uses it |
| A fact about the owner ("passport valid until…", "allergic to…") | Memory | With its source and date. A document that expires raises a deadline like a certificate does |
| The owner's mail archive, photo library, chat exports | Memory (as a collection) | The files stay where they are; LED knows the collection, its freshness and its size |
| The job that fetches a collection | Infrastructure | A scheduled job like any other, linked from the collection |
| What an agent remembers about how the owner likes to work | Memory | Visible and editable by the owner, not hidden in the agent |
| What the Concierge learned about the estate | Knowledge and records | It is about the estate, not about a person |
| A contact (another person) | Memory | Other people's data: never leaves the estate, never shown to another owner by default |
| A podcast, a news feed | Lounge | Never sent to a model provider unless the owner allows that for the module |
| A decision ("we use SQLite") | Knowledge and records | Linked from the project in Studio |

Rule behind the table, and the first rule of the whole division: **a thing lives where it is managed; everywhere else it is a link to the same page.** There is still one page per thing.

### Tabs per domain

At most five tabs each, as in VibeSynergy. Modules fill them; a domain with one module shows that module's pages directly.

| Domain | Tabs |
|---|---|
| Reception | Now · Requests · Problems · Deadlines · Views |
| Infrastructure | Overview · Hardware · Network and routes · Services · Backups |
| AI | Agents · Tasks · Threads · Models · Usage |
| Studio | Projects · Repositories · Releases · Design · Ideas |
| Security and privacy | Overview · Vault · Access · Exposure · Privacy |
| Knowledge and records | Handbook · Runbooks · Decisions · Logbook · Logs |
| Memory | Overview · People · Topics · Timeline · Sources |
| House | Overview · Rooms · Devices · Automations · Energy |
| Lounge | One tab per module (News · Podcasts · Reading list · …) |

Dutch short names for the bar: Receptie, Infra, AI, Studio, Beveiliging, Kennis, Geheugen, Huis, Lounge.

### Navigation with more than five destinations

VibeSynergy's rule stays: five places in the bar, no hamburger for the main ones.

- **Wide screen**: the domains are the top bar. When they no longer fit at the current width and language, the bar shows the pinned ones and "All", as on the phone. Nothing is ever cut off or scrolled sideways.
- **Phone**: the bottom bar holds **Reception, three domains the owner pinned, and "All"**. "All" opens the full list of domains under the two headings Estate and Private, as large rows with their status (how many open incidents, how many items waiting). The default pins are Infrastructure, AI and Security and privacy.
- Search, the bell and the Concierge button stay in the header on every page.

## Modules

Everything in LED except the core is a module. That is what makes it easy to change, adjust and extend.

**The core** is small and always there: sign-in and tokens, the policy table, the register of things and observations, Reception, search, the logbook, the shell, settings, backup. Nothing else is assumed.

**A module declares, in one description file:**

| It declares | Meaning |
|---|---|
| Name, icon, accent, in both languages | How it appears |
| Its home domain | Where its pages go |
| Kinds of things it adds | With their fields and their home domain |
| Pages and tabs | What it shows |
| Adapters | What it can read, and with what reach |
| Actions | What it can change, each with a risk class and either an undo or the declaration that it is irreversible |
| API paths and MCP tools | With the scopes they need |
| Settings | Editable in the interface |
| Data class | Public, private, personal, intimate or secret. Decides what may go to a model provider and how long it is kept. Intimate is personal data about a person's life (health, money, relations, messages, other people): see [Memory](#the-memory-domain-in-short) |
| What it needs | A worker of its own (and why), network access, other modules |

Rules that keep it modular in practice, each enforced by a test:

- A module talks to another only through the core's service layer. No reaching into another module's storage or code.
- Switching a module off removes its pages and tools, stops its workers and jobs, revokes its credentials, and keeps its data. Switching it on again brings pages and tools back; credentials are issued anew.
- A module cannot widen the policy table, register a high-class action without the core's review flag, or add a way around sign-in.
- Two tiers. A module that reads intimate data or personal data about the household needs a boundary of its own and is never a display module ([15](15-safeguards.md#8-modules-stated-more-exactly)). **Display modules** (News, Podcasts, a handbook viewer, a project list) run inside the web application with no extra rights: cheap to write, safe to add. **Powered modules** (Vault, Routes, anything that changes the system) need a worker and go through the full design gate.
- Domains, tabs, the status words and the pinned bar are data. Reordering, renaming or adding a domain is an edit in Settings, not a release.
- Third-party modules stay a later, deliberate step ([03](03-modules.md#adapters)); the module contract is designed for it from the start.

### The first modules

| Module | Domain | Tier | From |
|---|---|---|---|
| Estate register, checks, incidents | core | — | LED |
| Hardware and hosts, Network, Services, Backups | Infrastructure | display, with collectors | The current dashboard |
| Routes | Infrastructure | powered | Laddy |
| Agents and Hub | AI | display, write actions through policy | Simple A2A Hub |
| Models and usage | AI | display, calls through egress | new |
| Concierge | AI | powered (own process, no rights) | new |
| Projects, Repositories and CI, Releases | Studio | display | new |
| Design | Studio | display | The design system |
| Vault | Security and privacy | powered | Secrets Service |
| Access, Exposure, Privacy, Posture | Security and privacy | core views | new |
| Handbook, Runbooks, Decisions | Knowledge and records | display | An existing handbook, read from its files |
| Logbook | Knowledge and records | core | new |
| Logs | Knowledge and records | display, with collectors and redaction | The current dashboard |
| Memory (profiles, facts, topics, timeline, sources) | Memory | its own worker, `led-memory`, reading from the personal archive. Writing facts and forgetting come later as typed actions | An existing personal archive, later |
| House (rooms, devices, automations, energy) | House | its own worker from the first page, reading from the home-automation system through an adapter. Controls are typed actions behind their own gate | new, later |
| News, Podcasts, Reading list | Lounge | display. The feeds are public; what the person read or heard is personal and kept in the core | later |

## LED without AI

The rule set on 5 December 2026: when AI is unavailable, LED is the base where everything stands and can be changed. That is a requirement on every module, checked at every phase gate:

- **Everything is findable without a model.** Search over all things, pages, settings and documents works on the machine itself, in both languages, with filters by domain, kind, label and status. Every thing is reachable in at most three steps from its domain, and directly by search.
- **Everything is changeable by hand.** Whatever an agent or the Concierge can do, a person can do in the interface. No setting exists only in a prompt or a conversation.
- **Knowledge lives in LED, not in a model's memory.** Runbooks, decisions and the handbook are in Knowledge and records, readable offline from the estate. What the Concierge has learned is a visible list of notes there.
- **Each thing's page is the manual for that thing**: what it is, where it runs, how to restart it, where its logs and runbook are, who or what manages it.
- **The Concierge is a module in the AI domain** and can be off, paused or broken without any other page changing. The briefing falls back to its fixed form.
- **A paper trail for bad days**: `led export` writes the whole register, the runbooks and the settings as plain text files, so the estate can be understood even when LED itself is down.

## What this changes elsewhere in the design

- [06 Interface](06-interface.md): the shell shows domains instead of five fixed homes. Everything else on that page stands.
- [07 Roadmap](07-migration-roadmap.md) is the one place that says what is built when.
- [02 Identity](02-identity-access.md): scopes keep their names; a module's data class is an extra input to the policy table.

## The Memory domain in short

- **Connect, do not rebuild, do not copy.** A personal archive can be tens of gigabytes and has its own collectors and curation. LED reads its catalogue, its pages and its search through one adapter. The files stay where they are.
- **Every fact has a source.** A fact names the person it is about, where it comes from (a document, a message, the owner's own word), when it was true, and whether a person confirmed it. A fact proposed by an AI is marked as unconfirmed until the owner accepts it. Facts that disagree are shown side by side, never silently merged.
- **Data class intimate.** The default is: nothing goes to a model provider outside the estate. A local model may read it. The owner can open one collection or topic to one provider, as a recorded decision with an end date.
- **Agents ask, they do not browse.** An agent gets a scope per collection or topic and asks a question; it receives the passages that answer it, with their source. No bulk export through the API or MCP. Every read is in the logbook, and an unusual amount of reading is a signal.
- **More than one owner.** Each person has a space of their own. A shared space exists only for what both put there. One owner cannot read another's space, also not through the Concierge.
- **Other people.** Mail, messages and photos contain other people. Their data stays inside the estate, is never used to build a page about them beyond what the owner writes, and is left out of anything shared.
- **Forgetting is real, and a mistake can be undone.** "Forget this" hides an item at once from everything built on it, and removes it for good after an undo window; until then it can be brought back, and after that a backup is the way back, on the owner's choice ([15 §5](15-safeguards.md#5-forgetting-is-a-protocol)). It says what could not be removed. Only a person can do it, with a passkey.
- **Without AI it is a wiki with search.** Pages, the timeline and full-text search work on the machine itself. AI adds summaries and proposes facts.
- **After the vault, the most valuable thing in the estate.** It gets the same shape of protection: a worker of its own that holds the grants, opens a space only on the owner's passkey and keeps read budgets ([15](15-safeguards.md#3-memory-has-its-own-guard)), and its own entry in the [threat model](08-threat-model.md#the-personal-database).
- **Not in the first phases, and behind its own gates** ([15](15-safeguards.md#12-gates-for-memory-and-house)). Until its worker exists, LED shows only the list of collections, no content.

## The House domain in short

- **Connect, do not rebuild.** A home-automation system (see [14](14-landscape.md#8-home-automation)) already knows thousands of devices. LED reads rooms, devices, states and automations from it through one adapter and shows them as things, with stewards and signals like everything else.
- **Data class personal.** Presence, door and camera data say when someone is at home. Nothing from House goes to a model provider unless the owner allows it, per room or per thing.
- **Controls are typed actions, classed by what they cause.** A lamp is low; a scene has the class of the most serious thing it sets. Heating schedules are medium. A lock, an alarm, a garage door or anything that opens the house is high: a person confirms it with a passkey, and the Concierge can never do it, in any mode.
- **Safety signals pass everything.** Smoke, water and alarm signals are severity 1 and ignore quiet hours. LED is a second route for them, never the only one: the home system and the devices themselves keep their own alarms.
- **Not in the first phases, and behind its own gates** for reading and for controls ([15](15-safeguards.md#12-gates-for-memory-and-house)).
