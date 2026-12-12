> Superseded in part by [ADR 0001](../../../adr/0001-mvd-monorepo.md) (11-12-2026): LED is now the MegaVibe Dashboard, one monorepo and one app. These pages remain background; the ADR wins where they differ.

# LED design: one estate, one front door

**Luxor: Estate Dashboard for Humans and AI.** A MegaVibe design. Status: approved on 5 December 2026 (phase 0). Nothing in this folder is built yet.

[Nederlandse samenvatting](../ONTWERP.nl.md)

## What changed on 11 December 2026

LED is built modular from the start: a light umbrella, and every part plugs in through one module contract (manifest, health, one sign-in, events through the hub). The hub is the nervous system of LED. See [17 Modules and the module contract](17-module-contract.md).

## What changed on 5 December 2026

Until today LED was one of four separate tools: a read-only dashboard next to Laddy the Caddy (proxy routes), Secrets Service (vault) and Simple A2A Hub (agent forum and tasks). Decided on 5 December 2026:

- LED becomes the single product we build on. The three other tools continue as **modules inside LED**. Their repositories stay until LED has taken over their functions, and can then be removed.
- One place where everything runs: **one sign-in**, one API with API tokens, one MCP server.
- A new part, the **Concierge**: an AI that watches the estate, explains it and steers it, with a chat window in LED. Model providers are connected by API key or OAuth.
- Design, artwork and themes must flow together as one family.
- The current live dashboard of the maintainer's own estate is the reference for which information belongs in LED.

## The product in one paragraph

LED is the house where an owner finds, checks and controls everything they run: AI providers, models, agents, hardware, networks, services, software, domains, backups, secrets and routes. People use the web interface. Agents use the API and MCP with their own tokens. The Concierge watches all of it and helps. LED makes cooperation between these parts possible, easy and safe: every actor has its own identity, every action goes through one permission check, and everything that matters is written down.

## Design principles

1. **Unknown is not healthy, missing is not zero.** Every fact has a source, a time and a freshness window. Old facts are shown as stale.
2. **What needs you comes first.** Reception opens with decisions, approvals and incidents. Inventory comes after.
3. **One permission path.** A human click, an agent call and a Concierge proposal all become the same typed action, checked by the same policy, written to the same audit log.
4. **Text never grants authority.** A message, a tool result, a web page or a model answer is data. Only signed-in people and scoped tokens carry rights.
5. **Small trusted parts.** The web application holds no vault key and no system rights, and secret values and vault tokens never pass through it. Parts that hold power are small, separate, are the authority for their own grants, and accept only narrow commands.
6. **The base without AI.** LED is where everything can be found and changed by hand. Every screen and every action works with the Concierge switched off, and no knowledge lives only in a model.
7. **No vendor is required.** Any model provider, or none. A local open-weight model is a first-class option.
8. **Reversible by default.** Preview, apply, roll back. Acts that cannot be undone need a fresh confirmation by a person.
9. **One language of design.** One shell, one status vocabulary, one set of tokens and components, in English and Dutch.
10. **Modular.** A small core; everything else is a module in a domain that can be switched on, off, changed or added without touching the rest.
11. **A generic product.** The maintainer's own estate is one private profile. The repository holds only synthetic data.
12. **Build once.** Asked for on 5 December 2026: avoid double work. "First this, later that" is chosen only when the first step is kept, not thrown away. Where the later step is certain, it is designed now and built once. Where it is uncertain, it is not prepared for at all.

## The documents

| Document | What it settles |
|---|---|
| [01 Architecture](01-architecture.md) | Processes, privileges, storage, technology, repository layout |
| [02 Identity and access](02-identity-access.md) | People, agents, sessions, passkeys, tokens, scopes, approvals, audit |
| [03 Modules](03-modules.md) | Reception, Estate, Agents and Hub, Vault, Routes, actions |
| [04 Concierge](04-concierge.md) | What the AI may see and do, providers, chat, budgets, safety |
| [05 API and MCP](05-api-mcp.md) | The HTTP API, the MCP tool surface, events |
| [06 Interface and house style](06-interface.md) | Navigation, pages, wording, themes, artwork, accessibility |
| [07 Migration and roadmap](07-migration-roadmap.md) | Merging the four repositories, moving a live estate, phases and gates |
| [08 Threat model](08-threat-model.md) | What LED defends, against whom, and what it does not promise |
| [09 Journeys and acceptance](09-journeys.md) | First run, lost device, and the daily-use scenarios every release must pass |
| [10 Review record](10-review.md) | The independent evaluation and what was done with each finding |
| [11 Domains and modules](11-domains.md) | How LED is organised: domains, modules, the words, and LED as the base without AI |
| [12 Inventory of objects](12-inventory.md) | Every level and every kind of thing: what it shows, what can be changed, who looks after it |
| [13 Signals and notifications](13-signals.md) | How anything asks for attention, who is told, and how |
| [15 Safeguards across domains](15-safeguards.md) | The mechanisms behind 11 to 14 after the second and third review: roles and access, action classes, the guard on Memory, data classes, forgetting, safety signals, gates, and where each promise is proven |
| [16 Action catalogue](16-action-catalogue.md) | Every action with its effects, class, executor and who may do it; the file the permission checks are generated from |
| [Phase 1 plan](../plan/phase-1.md) | The pieces of phase 1, their order and what each must prove |
| [14 Landscape](14-landscape.md) | What already exists that resembles LED, what each offers, and what LED learns, connects to or leaves alone |

## Ideas waiting for research

Recorded so they are not lost. None is designed yet and none is part of phases 0 to 8.

| # | Idea | Priority | State |
|---|---|---|---|
| I1 | **One memory across all conversations.** The owner talks with several providers and models in separate sessions. LED and the Concierge should know of those conversations and bring them together, so that decisions and agreements made in any of them are remembered and handled in one place. | 3 (low), asked 5 December 2026 | Needs deep research first. Starting points below |

Starting points for I1, not conclusions:

- **Three possible routes.** Sessions write to LED themselves through MCP (a decision, an agreement, a note); LED collects conversation exports or transcripts as a collection in Memory; LED hands every session the same starting context (rules, open decisions) so each model begins from one truth. Probably a mix.
- **Where it lands.** A decision about the estate is a decision in Knowledge and records; an agreement about the owner is a fact in Memory. Both kinds exist in [12](12-inventory.md). Anything a model extracted stays "unconfirmed" until the owner accepts it.
- **What research must answer.** What each provider and client really allows (export, MCP from cloud clients, their own memory features) checked against official documentation; how to recognise the same decision made twice or contradicted later; which conversations may be read by which model (transcripts are intimate data, [15](15-safeguards.md#4-data-classes-travel-with-the-data)); how much the owner must confirm by hand before it becomes a burden.

## Decisions

**Phase 0 approved on 5 December 2026**, with two conditions now in the design: forgetting can be undone after a mistake ([15 §5](15-safeguards.md#5-forgetting-is-a-protocol)), and each person decides what their phone shows ([15 §10](15-safeguards.md#10-daily-use-on-a-phone-flows-that-must-pass)).

**All decided on 5 December 2026**: every recommendation below was agreed, with principle 12 (build once) as a condition on how they are carried out, and with D10 changed to a director session. The roadmap was checked against principle 12 on the same day; the result is in [07](07-migration-roadmap.md#checked-against-build-once).

| # | Decision | Recommendation |
|---|---|---|
| D1 | Process layout: one process, or a front door with small privileged workers | Front door plus workers; secrets do not travel through the front door ([01](01-architecture.md#process-layout)) |
| D2 | Database | SQLite. Under principle 12 nothing is prepared for a move to PostgreSQL; that would be a new decision ([01](01-architecture.md#storage), [07](07-migration-roadmap.md#checked-against-build-once)) |
| D3 | Sign-in | Password plus a required passkey; one passkey confirmation per sensitive act, checked by the part that performs it ([02](02-identity-access.md)) |
| D4 | Cloud chat apps as MCP clients (they need OAuth) | Later, as an optional part; tokens first ([05](05-api-mcp.md#oauth-for-cloud-clients)) |
| D5 | Family look: which palette is the LED default | New `led` palette on the house base, following the device's light or dark setting ([06](06-interface.md#themes)) |
| D6 | Artwork: redraw the hotel in the same outline style as the three figures | Yes, and make the figures hotel staff ([06](06-interface.md#artwork)) |
| D7 | License of Laddy and Secrets Service code (neither has a license file) | **Decided 5 December 2026:** MIT for everything. License files are proposed in each repository; their code is imported only after those are merged |
| D8 | The standalone tools after the merge | **Decided 5 December 2026:** their repositories can be removed once their code is merged and LED runs on its own with their functions ([07](07-migration-roadmap.md#bringing-the-four-repositories-together)) |
| D9 | How far the Concierge may act on its own | Start in mode "Propose"; add single low-risk actions to its autonomous list after it has earned it ([04](04-concierge.md#modes)) |
| D10 | Which session builds LED | **Decided:** an LED Director session, set up like the Directors of other projects: it leads, decides and reports; building is done by agents it starts; an agent that did not build reviews |
