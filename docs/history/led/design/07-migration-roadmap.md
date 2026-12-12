# 07 Migration and roadmap

[Back to the design index](README.md)

## Bringing the four repositories together

> **Superseded on 11 December 2026:** the modules are not imported. Laddy, Secrets Service and Simple A2A Hub keep their own repositories and join LED through a module contract. The empty `led/hub`, `led/vault` and `led/proxy` packages were removed. The text below is kept as history.

- This repository becomes the one place where LED is built. Its name can stay.
- **Laddy** and **Secrets Service**: their domain code is imported with its history (a subtree import), then moved into `led/proxy` and `led/vault`. Their tests come along and must stay green through the move. Their web layers, interfaces and logins are not imported.
- **Simple A2A Hub**: its design documents are folded into this design ([03](03-modules.md#agents-and-hub-working-together), [05](05-api-mcp.md)). No code exists to import.
- Before import, Laddy and Secrets Service each get a license file (decision D7), since neither has one and this repository is MIT.
- The three other repositories stay as they are while LED is being built, and get a short notice at the top of their README that work continues in LED. Existing tags are never changed.
- **Removal (decided 5 December 2026):** a repository can be removed once its code is merged and LED runs on its own with that tool's functions. Per repository that means, checked and written down:
  1. its code is in this repository with its history (the subtree import), and its tests pass here;
  2. the LED module that replaces it has passed its phase gate, including the adopt and way-back proof;
  3. every estate that ran the standalone tool has moved, and the way-back window has ended;
  4. open issues and anything else that lives only in that repository (release files, discussions) have been moved or deliberately dropped;
  5. links to it from this repository, the design system and other documentation point to LED.
  The Hub repository holds only design documents; it can go as soon as this design is approved and merged, since everything in it is carried over here.
  Removal itself is done only on an explicit go for that repository at that moment, because it cannot be undone.
- LED starts its own version line at `v0.0.1-alpha.1`.

## Moving a running estate into LED

Nothing in a live estate changes because of this design. When the modules exist, each move is a separate, announced step with a way back.

| From | To | How |
|---|---|---|
| A running Secrets Service | LED Vault | A dry run on a copy comes first, including a restore of LED's own backup of it on a clean machine. At cut-over the old service is stopped, its database is copied, and the vault worker adopts the copy (same schema, same key). Existing tokens keep working on the old paths. Way back: within the agreed window, stop the vault worker, export the entries written since cut-over (a tested command), start the old service on the original and import them. After the window the original is archived, not deleted |
| A running Laddy | LED Routes | Dry run on a copy. At cut-over the old service is stopped and the proxy worker adopts a copy of the route state and Caddy data. Routes keep their host names. Way back: stop the proxy worker and start the old unit on the original state; route changes made in between are listed for re-entry |
| A hand-built status dashboard | LED Estate and Reception | Its services, checks and thresholds are written once in LED's estate description format, outside the repository; no importer is built. LED then runs **in shadow** next to the old dashboard until both agree for two weeks. Only then does alerting move |
| A shared folder between two agents | LED Hub | Both agents get tokens and use tasks and threads. The folder stays as fallback until the round trip is proven both ways |

Each adopt command is tested on synthetic copies in CI. The owner's real configuration never enters the repository.

## Phases and gates

How phase 1 is built, piece by piece, is in the [phase 1 plan](../plan/phase-1.md).

A phase is done when its gate passes, not when its code exists. Every phase ships in English and Dutch, on phone and desktop, with permission tests and failure-state tests for everything that crosses a trust boundary.

| Phase | Delivers | Gate (each line is pass or fail) |
|---|---|---|
| **0 Design** | This design, reviewed; the decisions; the action catalogue ([16](16-action-catalogue.md)); the design-system additions agreed | The catalogue is complete and checked against [02](02-identity-access.md#policy) and [15](15-safeguards.md). The design is approved. No code before this |
| **1 Foundation, read-only** → `v0.0.1-alpha.1` | Installer with the bootstrap ingress; gateway; sign-in with password and passkey, recovery path; read-scope tokens; permission checks and tests generated from the action catalogue; audit chain with outside checkpoints; the core with the module contract and its registration gate; the domain shell and the `led` palette, built in the design system and vendored; search; the register with the complete thing model, observations (source authority, receipt time, freshness ceilings) and 14 days of raw history; the Infrastructure display modules; the push adapter and four collectors (systemd, HTTP, host, result marker); the one check engine and the one signal model (problems and deadlines shown, the bell, one channel, and each person's choice of what the phone shows); `led-egress` for LED's own outbound calls; a fixed-text briefing; read-only API and MCP; the estate description format and the demo estate written in it; `led backup` and `led restore`; upgrade and roll back to the previous version; a simple heartbeat to an outside address | Installs on a clean machine in under 15 minutes by following the guide, without the owner's estate. Restore on a second clean machine reproduces the estate. Upgrade and roll back both work. Unknown, stale and disagreeing sources display correctly. Every row of the policy table has a passing test, refusals included. The five daily-use scenarios of [09](09-journeys.md) pass on a phone at 320 pixels in both languages. Automated accessibility pass is clean. The heartbeat is seen outside, and stopping LED raises the outside alert |
| **2 Estate complete** | The remaining adapters and checks; routing of signals with responsibility, escalation, digests, quiet hours and more channels; needs-you with agent API; time-series roll-ups; Knowledge and records (handbook viewer, logbook, logs); the owner's estate described in the estate description format | Shows everything the reference dashboard shows, plus per-item freshness and history, proven by a **parity matrix with evidence**: a searchable service catalogue with working links and access, module tiles, live health and status including stale and outage behaviour, the owner-action list and its decision flows, preservation of data and configuration, desktop and phone, privacy boundaries, and a tested roll back. The comparison is made read-only against the running dashboard; action paths are tested with synthetic fixtures only. Until every row passes, the old dashboard stays the live one. Two weeks of shadow agreement on a real estate, with every difference explained. Grouping tests with independent simultaneous failures pass |
| **3 Vault** | The vault worker with its own listener and Secrets Service's store, vault tokens, passkey confirmation per act, consumers and credential release through `led-egress`, vault audit, the adopt importer | All 45 inherited tests pass. The gateway process has no path to a value or a vault token (shown by test and by inspection of the unit's permissions). Operation journal and crash outcomes tested. Adopt, restore and way-back proven on a copy before any real secret moves |
| **4 Concierge, reading** | The concierge process (no network, no keys), provider connections as consumers, the chat panel, Explain mode, the briefing in sentences, budgets, data policy, the reference-model and injection tests | Works with one hosted and one local model. All injection cases fail closed. LED is unchanged with it switched off. Pause stops it within a second |
| **5 Routes** | The proxy worker with Laddy's model, previews per session, public routes with passkey confirmation, history, recovery command, the adopt importer | All 53 inherited tests pass, plus new ones for interrupted applies. LED cannot route to its own internals (tested). Adopt and way-back proven on a copy |
| **6 Agents and Hub** | Agent registry, threads, tasks with leases and outbox, poll and local wake delivery, write tools in MCP, limits, epochs for revocation | Two separately authorised agents exchange an approved task and its result; a third cannot see it. Survives a restart without duplicates. Disabling an agent takes effect in every worker, also one that was down. Replaces one real hand-built agent channel |
| **7 Concierge, steering** | Propose mode with action cards, the operator worker with its allow-list, the autonomous list | Every action goes through the policy table and the audit chain. Autonomous mode is limited to listed low-risk actions with their limits (tested). Pause freezes queued proposals |
| **8 Beta** → `v0.1.0-beta.1` | Operator guides in both languages, known limits written down, the full Dutch translation of the design and guides | Clean install, upgrade, restore and role boundaries proven on a second, independent estate. An independent security review of identity, vault, proxy and Concierge against the [threat model](08-threat-model.md), with findings fixed or accepted in writing |
| Later | OAuth for cloud MCP clients, more people and roles, vendor wake adapters, agent-to-agent federation, signed third-party adapters, `led run` for outside jobs, the full set of figures. Studio and Lounge display modules can be added at any time after phase 1 | Each on its own decision |

Why this order: first prove one useful, read-only LED that installs, restores and upgrades cleanly, and let it run next to the existing dashboard. Only then does LED take on power: first the vault (its code exists, it is the most sensitive part, and provider keys and adapter credentials need it), then the rest. Reading before steering, for people and for the Concierge alike.

## Gates for Memory and House

The domains Memory and House ([11](11-domains.md)) change what LED protects, not only how it is organised. They are not part of phases 1 to 8. Each arrives behind its own gate, in this order at the earliest: House reading after phase 2; Memory reading after phase 3 (it reuses the vault's pattern of a guarding worker); House controls and Memory for agents after phase 7; forgetting together with Memory reading. The gates and what passes them are in [15 Safeguards](15-safeguards.md#12-gates-for-memory-and-house). Each of the two domains gets its own detailed design, independently reviewed, before its first gate ([15 §13](15-safeguards.md#13-where-each-promise-is-proven)). This section is the one place that says when; other pages point here.

## Checked against "build once"

Principle 12 ([README](README.md#design-principles)) was checked against this roadmap on 5 December 2026, before phase 1. A staged step is fine when the first step is kept. It is double work when the first step is replaced.

**Staged and kept.** These stand as written.

| Step | Why the first part stays |
|---|---|
| Read-only in phase 1, power later | Every later module reads the same register, policy table, audit chain and shell |
| A fixed-text briefing, sentences in phase 4 | The fixed form is the briefing without AI and the fallback for ever |
| 14 days of raw history, roll-ups in phase 2 | Roll-ups are computed from the raw rows; nothing is replaced |
| Four collectors, the rest in phase 2 | Adapters are added next to each other on one contract |
| Bearer tokens first, OAuth for cloud clients later | Tokens stay the way in for local agents and scripts |
| The bootstrap ingress before Routes | It stays as the fixed recovery route when Routes exists |
| The heartbeat before the outside check | The heartbeat answers "is LED alive", the outside check "is the estate reachable". Both stay |
| Concierge reading before steering | Steering adds proposals on top of the same process, providers and budgets |

**Changed, because the first step would have been thrown away.**

| # | Was | Now |
|---|---|---|
| B1 | A storage layer written against a narrow interface so that a move to PostgreSQL stays possible | PostgreSQL is uncertain, so nothing is prepared for it. LED uses SQLite directly, with schema migrations from the first commit and one data-access module per store. The PostgreSQL option leaves the "Later" row; if heavy use ever asks for it, it is a new decision with its own design |
| B2 | A dashboard importer in phase 2, used once | No importer. One **estate description** format (things, sources, checks, thresholds, responsibilities) is built in phase 1. The demo estate is written in it, `led export` writes it, and an owner's real estate is described in it once, outside the repository. The two weeks of shadow running stay |
| B3 | Incidents in phase 1, sustained rules and grouping in phase 2 | One check engine in phase 1 with every rule form of [03](03-modules.md#checks-and-incidents) (two runs in a row, sustained for, expected age, counts) and grouping by declared dependency. Phase 2 adds checks and adapters, not a second engine |
| B4 | Signals of two kinds in phase 1, routing in phase 2 | One signal model in phase 1 with every kind, the safety category and the fields for responsibility, escalation and muting ([13](13-signals.md), [15 §7](15-safeguards.md#7-safety-signals)). Phase 2 switches on routing, escalation, digests and more channels; the tables do not change |
| B5 | The register grows a field at a time as domains arrive | The thing model of [12](12-inventory.md) is complete in phase 1: kind, home domain, labels, responsibility, data class, source and revision. The module contract with its two axes and the registration gate ([15 §8](15-safeguards.md#8-modules-stated-more-exactly)) is part of the core from the start. Later domains add kinds, not columns |
| B6 | House as a display module inside the web application first, a worker later | House reads personal data, so it is built once behind its own worker boundary. Until its gate, LED has no House pages. The same for Memory: until `led-memory` exists, a collection is an ordinary thing in the register (name, freshness, size, from the job that fetches it); no temporary reader is written |
| B7 | The shell and dashboard components built in LED, moved to the design system later | They are built in the design system and vendored into LED from a tagged release, in phase 1 |
| B8 | The policy table written out in documents, and again as code | [policy/actions.yaml](policy/actions.yaml) is written once, in phase 0, as the action catalogue ([16](16-action-catalogue.md)). In phase 1 the permission checks and the tests are generated from that same file |

**Thrown away on purpose.** Two things are used once and then dropped. They are kept in the plan because they protect live data, and they are small because the modules adopt the old stores as they are.

- The adopt commands and the way-back commands for a running vault and running routes.
- Old token paths that keep working after a vault cut-over. Whether they are needed at all is decided at the dry run in phase 3: with few consumers, new tokens at cut-over are simpler.

**The preview that exists.** A synthetic preview was built before this design. It is not the base of phase 1 and is not merged. Its bilingual Reception, its three inventory categories and its tests are read as input; what fits is rewritten on the phase 1 model.

## What must be true before any release is called deployed

- Built from the tested commit, artefact verified.
- The live result checked: sign-in works, each enabled module answers, a known observation arrives, the heartbeat is seen outside.
- The way back (roll back to the previous version, restore from backup) written down and tried for this release. All of this exists from phase 1.
- A public GitHub release makes nothing public on any estate.

## Risks to the plan

| Risk | Answer |
|---|---|
| The scope is large for one product | Modules can be switched off; each phase is useful on its own; the gate, not the calendar, decides |
| The worker split costs more than it protects | It is reviewed at the end of phase 3 with real numbers: units, failure cases, lines of protocol code. The module boundaries stay either way |
| MCP and provider features change quickly | Protocol versions and provider capabilities are tested and recorded per release, never assumed from a name |
| SQLite limits under many agents | Measured in phase 6. A move to another database is not prepared for; if the numbers ask for it, it is designed then |
| The design system lags behind LED's needs | Its additions are part of phase 1, with a tagged release that LED vendors |
| One builder, no second pair of eyes | Every phase gate includes a review by an agent that did not build it; the beta gate includes an independent security review |
