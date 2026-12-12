# 12 Inventory of objects

[Back to the design index](README.md)

Added on 5 December 2026 on request: for every part of LED, what can it be, what does it show, and what can be changed. This is the catalogue the module builders work from. It extends the short list in [03](03-modules.md#resources) and uses the words of [11](11-domains.md). How things ask for attention is in [13 Signals and notifications](13-signals.md).

> Reviewed on 5 December 2026. [15 Safeguards](15-safeguards.md) supplies the mechanisms behind this page and decides where the two disagree.

## The levels

| Level | What it is | Shows | Can be changed |
|---|---|---|---|
| **Estate** | Everything of one owner | Name; overall state (worst open signal); counts per domain; what waits for the owner; cost this month where reported; LED's own version, health and last backup | Name; people and roles; which modules are on; order and pinning of domains; quiet hours; notification channels; default thresholds; data policy; backup and restore |
| **Domain** | An area of the owner's world | Roll-up state; number of things per kind; open signals; items waiting; its stewards; its modules; recent changes; cost where reported | Name, icon, order; stewards; tabs; default signal routing for its things; which modules live in it |
| **Module** | A building block | Version; on or off; health of its own workers and adapters; the kinds, actions and tools it adds; its data class; what it is allowed to reach | On or off; its settings; its adapters' configuration; the scopes it offers |
| **Thing** | Anything registered | See "Every thing" below | See "Every thing" below |

## People and roles around an object

Every estate, domain and thing can have people or agents attached, in three roles:

| Role (EN / NL) | Means | Gets |
|---|---|---|
| **Accountable / Verantwoordelijke** | Decides about it. Always a person | Escalations. Approvals follow the policy table, not this role |
| **Steward / Beheerder** | Keeps it working. A person or an agent | Its signals first; tasks that follow from them |
| **Follower / Volger** | Wants to know | Its signals as information |

- These roles say where signals go. They give **no access and no authority**: see [15](15-safeguards.md#1-three-things-that-were-mixed-up).
- A thing without a steward inherits one from its parent, then its module, then its domain, then the estate owner. The page always shows who it resolved to and from where.
- A thing marked **important** must have a steward of its own. If it has none, that is itself a signal ("no steward"). A domain must always have at least one steward.
- An agent can be a steward. Its signals then arrive as tasks through the Hub, with a time limit after which a person is asked.

## Every thing

Every kind of thing has the same page layout, so the owner learns it once. A kind fills in the sections that apply to it.

| Section | Contents | Changeable |
|---|---|---|
| **Identity** | Name in both languages, kind, icon, short description, ID | Name, description, icon |
| **Place** | Home domain, parent, where it runs or stands, labels | Labels; parent where the kind allows |
| **Responsibility** | Owner, stewards, followers, and where they were inherited from | All three |
| **State** | Status with word, icon and colour; since when; which source said so and when; importance (important, normal, minor) | Importance; a maintenance window; mute until a set time |
| **Facts** | Properties that change rarely: versions, sizes, addresses, expiry dates | Only facts the owner keeps by hand (purchase date, location, notes). Measured facts are never edited |
| **Measurements** | Numbers over time, each with unit, latest value, trend and range | Thresholds for its checks; how long history is kept |
| **Relations** | Depends on; is used by; is part of; is managed in (a link to another domain) | Relations the owner declares. Discovered ones are marked as such |
| **Knowledge** | Runbook, documentation, decisions, notes | Add and edit notes; link documents |
| **Signals** | Open signals; recent ones; what it normally signals | Routing overrides; snooze; acknowledge |
| **Access** | Who may see it and act on it; how many secrets it uses (never the values); tokens tied to it | Through Security and privacy |
| **Actions** | The typed actions this kind offers, each with risk class and undo | — (running them goes through the policy table) |
| **Logbook** | Who changed or did what to it, and when | — |

"Changeable" always means: by a person with the right role, or by an agent whose token allows it, through the same action path, written to the logbook.

## Kinds per domain

Risk classes behind actions: (L) low, (M) medium, (H) high, as in [02](02-identity-access.md#policy). Actions exist only where the owner marked the thing as controllable by LED.

### Infrastructure

| Kind | Shows | Can be changed / actions |
|---|---|---|
| **Computer / host** | State and uptime; processor load and temperature; memory; each disk's use and health; network traffic; accelerator use; power draw where measured; operating system and kernel version; pending updates and "restart needed"; services, jobs and containers on it; failed units; listening ports; last backup; hardware details, purchase date, warranty, location (kept by hand) | Thresholds; maintenance window; hand-kept facts. Actions: restart a listed service (M), install updates (M), restart the machine (H), shut down (H), wake over the network (L) |
| **Accelerator (GPU)** | Load, memory in use, temperature, power, which runtime uses it | Thresholds |
| **Disk, volume** | Size, used, growth and "full in about N days", health readings, mount state | Thresholds |
| **Network storage (NAS)** | Reachable, free space, volumes, shares, health | Thresholds |
| **Power (UPS)** | On mains or battery, charge, runtime left, load | Thresholds |
| **Network** | Address ranges, gateway, devices seen, internet reachability and speed where measured | Hand-kept facts; labels for devices |
| **Network device** (router, switch, access point) | Reachable, firmware version, uptime, clients | Hand-kept facts |
| **Private-network peer** | Online, last seen, addresses, key expiry, whether it is an exit node | Importance (is its absence critical) |
| **Domain name** | Registrar, expiry date, automatic renewal, name servers, registered contacts present or missing, DNS records, which routes and services use it, stewards | Stewards; renewal reminders; notes. Later, with a registrar adapter: change a DNS record (H) |
| **DNS record** | Name, type, value, where it points inside the estate, whether it still resolves as expected | Through the domain name |
| **Certificate** | Names covered, issuer, expiry, how it renews, last renewal result, which routes use it | Reminders. Action: renew now (L) |
| **Route** | Host name and path, target service, access level (local, private, public), state, certificate, last change and by whom | Through preview and apply (M; public H); roll back (the class of the state it restores) |
| **Service** | Running or not, since when, restarts, version, port, health check result, memory and processor use, the app or project it belongs to, its log | Health check settings; thresholds. Actions: restart (M), stop or start (M) |
| **Application** | Address to open it, icon, description, version, the services, database, routes and backups behind it, its project in Studio | Catalogue entry (name, icon, description, order); links |
| **Scheduled job / timer** | Schedule, last run, result and duration, next run, expected interval | Expected interval; thresholds. Action: run now (L or M, per job) |
| **Container** | Image and version, state, health check, restarts, resources | Actions: restart (M) |
| **Database** | Engine and version, size and growth, connections, last backup, named counts the owner chose | Thresholds; which counts to show |
| **Backup set** | What it covers, where it goes, last success, size, age against expectation, last restore test, drift between copies | Expected age; thresholds. Actions: run now (L), run a restore test (M) |

### AI

| Kind | Shows | Can be changed / actions |
|---|---|---|
| **Provider account** | Reachable, how it is connected (key or OAuth), which models it offers, usage and cost this period, rate limits hit, data policy that applies | Data policy; budget; reconnect (H, through the vault) |
| **Subscription or allowance** | Plan, period, used and remaining where reported, reset date, price | Reminders; hand-kept price and renewal date |
| **Model** | Provider, capabilities as tested (tools, structured answers, context size), price per unit where known, who uses it | Role assignment (conversation, background, fallback); "local only" marks |
| **Local model runtime** | Running, models loaded, queue, memory, speed, which accelerator | Thresholds. Actions: load or unload a model (L), restart (M) |
| **Agent** | Presence (active, idle, stale, offline, disabled), what it is working on, owner, role description, proven capabilities, current model, limits, tokens (count and expiry), usage and cost, recent results, things it is steward of | Description; limits and scopes (narrowing only; widening is a new grant by a person, H); stewardships. Actions: pause (L), disable (M), revoke its tokens (M) |
| **Agent session** | Where it runs, since when, last activity, context use where reported | Action: end it (L), where the platform allows |
| **Task** | Request, author, assignee, state, deadline, budget used, steps and results | Priority, deadline, assignee, budget. Actions: approve, cancel, reassign |
| **Thread** | Members, last activity, linked tasks and things | Members; archive |
| **MCP server** | Reachable, tools offered, who may use it, last use | Who may use it |
| **Scheduled AI job** | As scheduled job, plus model used and cost per run | As scheduled job, plus budget |
| **Concierge** | Mode, model per role, budget used, last activity, notes it keeps, what it proposed and did | Mode; roles; budget; the autonomous list; its notes; pause |

### Studio

| Kind | Shows | Can be changed / actions |
|---|---|---|
| **Project** | Goal, state (idea, design, alpha, beta, live, retired), owner and stewards, repositories, running services, roadmap position, open decisions, last release, what waits for the owner | State; goal; links; stewards |
| **Repository** | Where it is hosted, public or private, default branch, last change, open pull requests and issues (counts, and those that wait for the owner), mirror state, license present or missing | Links; which counts matter |
| **Pipeline (CI)** | Last run and result per branch, duration trend, queue | Action: run again (L only when the pipeline has no deploy, publish or spending step; otherwise M) |
| **Pull request, issue** | Title, state, who it waits for, age | Read from the host. Changes happen at the host |
| **Release** | Version, date, kind (alpha, beta, stable), what changed, where it is deployed | Deployment marks (kept by hand or by a push from the release job) |
| **Design system** | Version, which products vendor which version, drift found | — |
| **Artwork asset** | Preview, sizes present, origin and rights, where it is used | Origin and rights notes |
| **Idea, roadmap item** | Text, project, state, priority | All of it |

### Security and privacy

| Kind | Shows | Can be changed / actions |
|---|---|---|
| **Vault folder** | Name, number of entries, who has which grant, last read, entries past their rotation age | Rotation age; grants (with confirmation) |
| **Secret entry** | Name, age, last read and by which kind of actor, rotation due, which consumers and things use it. The value only on "Show" | Value (with confirmation); rotation reminder |
| **Consumer** | Which entry, which exact destination, which operation, last use and result | Create, change destination, remove (H) |
| **Vault grant, token** | Label, kind, holder, scopes or grants, issued by, expiry, last use | Revoke (M); shorten its life (L). Never widen |
| **Person** | Name, role, passkeys (count, last used), sessions, last sign-in | Role, passkeys, sessions (H) |
| **Exposure entry** (derived) | One line per thing reachable from outside the machine: what, through which route, at which level (private network, public), protected how, since when, approved by whom | Through the route; mark as "known and accepted" with a note |
| **Data policy** | Per provider or destination: which data classes may go there; what was sent, by category and amount | The policy (H) |
| **Finding** | A weakness LED noticed: updates pending, a token without expiry, a secret past rotation, a public route without sign-in, a missing backup of the vault key, a thing without steward | Accept with a note and an end date; assign to a steward |

### Knowledge and records

| Kind | Shows | Can be changed / actions |
|---|---|---|
| **Document** (handbook page, guide) | Text, where it comes from (a file, a repository), last change, things it describes, how old it is against its review date | Text, where the source allows; review date; links to things |
| **Runbook** | Steps for one situation, the things and signals it covers, last used, last reviewed | As document |
| **Decision** | What was decided, when, by whom, why, what it replaces | Add; supersede. Never edit silently: a change is a new entry |
| **Note** | Free text on any thing, by a person, an agent or the Concierge, with author and time | Edit and delete by its author or the owner |
| **Log stream** | Recent lines of a service or job, redacted, with search and time range | How long it is kept; redaction rules |
| **Logbook entry** | Who did what to which thing, through which channel, with what result | Never |

### Memory

| Kind | Shows | Can be changed / actions |
|---|---|---|
| **Person profile** (an owner, a household member) | Name, the facts known, grouped by subject; documents that expire; open questions; who may read this space | Facts (add, correct, confirm); who may read (H) |
| **Fact** | The statement, about whom, the source, valid from and until, confirmed by a person or proposed by which model, sensitivity, other facts it disagrees with | Confirm, correct, retire. A correction is a new entry; the old one stays visible as replaced |
| **Topic page** (a person, a place, an event, a period, a subject) | Text, the facts and items it draws on, last change and by whom or what | Text; links; pin |
| **Timeline event** | What, when, where, who, the items behind it | Correct; hide from the timeline |
| **Contact** (another person) | Name, how the owner knows them, how to reach them, last contact, notes | Notes; merge duplicates. Marked as other people's data |
| **Collection** (mail archive, photo library, documents, messages, an export from a service) | What it holds, number of items, size, period covered, last addition, the job that fills it, its sensitivity, which agents and providers may read it | Sensitivity; who may read (H); how long items are kept |
| **Record** (a document, a photo, a message, a recording) | A preview where sensible, date, collection, what was extracted from it, where the original is | Label; link to a topic; forget (H, a person only) |
| **Memory bank** (an index agents can ask) | What it is built from, number of entries, when it was last rebuilt, who asked it and how often | Rebuild (L); which collections feed it (H); who may ask it (H) |
| **Agent memory about the owner** | The notes an agent keeps on the owner's preferences and agreements, per agent | Read, correct, delete, by the owner |
| **Curation queue** | Proposed facts, merges and pages that wait for a person | Accept, change, reject |

Memory carries the data class **intimate**. See [11](11-domains.md#the-memory-domain-in-short) for the rules.

### House

| Kind | Shows | Can be changed / actions |
|---|---|---|
| **Home hub** (the home-automation system) | Reachable, version, update available, number of devices and how many are unavailable, last backup, the service and computer it runs on | Connection (H, through the vault); which rooms and kinds LED reads |
| **Room / area** | Its devices; temperature, humidity and air quality where measured; lights on; open doors and windows; presence where the owner allows it | Name, order, steward; whether presence is shown |
| **Home device** (lamp, plug, thermostat, sensor, blind, speaker, appliance) | Available or not, state, battery, last seen, firmware, room, how it is connected | Room, name, importance. Actions, later: switch or set (L) |
| **Lock, alarm, garage door, gate** | State, last change and by what, battery | Actions, later: open, unlock, disarm (H, a person only); close, lock, arm (M). Direction decides: see [15](15-safeguards.md#2-actions-are-classed-by-what-they-cause) |
| **Camera** | Online or not, last motion time. No images in LED: a link to the home system | — |
| **Automation** | On or off, last run and result, what triggers it, which devices it touches | On or off (the class of what the automation does; unknown effects are refused). Editing stays in the home system |
| **Scene** | Which devices and states it sets | Action, later: activate (the highest class of anything it sets) |
| **Energy meter, solar, battery, charger** | Use and return now, today and this month, cost where a price is known, peak, state of charge | Price and tariff kept by hand; thresholds |

House carries the data class **personal**, like the Lounge domain. The home-automation system stays the place where devices are paired and automations are written.

### Lounge

| Kind | Shows | Can be changed / actions |
|---|---|---|
| **Feed** (news source, podcast) | Title, source address, last fetched, new items, state of the fetch | Add, remove, order, how often to fetch |
| **Item** (article, episode) | Title, date, summary or show notes, read or played, saved | Mark read; save; add to the reading list |
| **Reading list entry** | Title, source, added when, note | Note; done; remove |

Lounge modules carry the data class **personal**: nothing in them goes to a model provider unless the owner allows that for the module.

### Across domains

| Kind | Shows | Can be changed |
|---|---|---|
| **Label** | The things that carry it, across domains | Name, colour; add and remove from things |
| **View** | A saved filter with its current results and its own roll-up state | Filter, name, whether it appears in Reception, who follows it |

## Adding a kind

A module adds a kind by declaring: its name and icon in both languages; its home domain; its facts and measurements with units; the standard checks and signals it comes with; its relations; its actions with risk class and undo; and which adapter fills it. The page layout above comes for free. A kind without a source that fills it is allowed: the owner can register a thing by hand and keep its facts by hand, and LED marks every such fact as "kept by hand, last confirmed on…".
