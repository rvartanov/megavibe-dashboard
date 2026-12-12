# 16 Action catalogue

[Back to the design index](README.md)

Written on 5 December 2026 as the phase 0 deliverable that [15](15-safeguards.md#2-actions-are-classed-by-what-they-cause) asks for. The catalogue itself is [policy/actions.yaml](policy/actions.yaml). This page explains it.

## What the file is

One entry for every change LED can make: every "can be changed" and every action in [12](12-inventory.md), the acts of [02](02-identity-access.md), the vault, routes, Hub and Concierge acts of [03](03-modules.md) and [04](04-concierge.md), the signal acts of [13](13-signals.md), and the mechanisms of [15](15-safeguards.md). Reading is not an action and is not listed.

**In phase 1 the permission checks and their tests are generated from this file**: every entry gets a passing and a refusing test for each actor. Nothing is written twice. **Where [12](12-inventory.md) and this file differ, this file decides.** Where this file and [15](15-safeguards.md) differ, the file is wrong and is fixed.

## The fields

| Field | Meaning |
|---|---|
| `id` | Stable dotted name, such as `route.publish`. Never reused |
| `module`, `domain`, `kind` | Who registers it, where it lives, what kind of thing it acts on |
| `summary` | One plain sentence |
| `effects` | What it causes, as tags (below) |
| `class` | low, medium, high, or derived; `derived_from` says how |
| `reversible`, `undo` | "yes" with the undo action or how, or "no". Irreversible is always high |
| `executor` | The process that performs it ([01](01-architecture.md#process-layout)); `led-house` is the working name of the House worker |
| `who` | For person_owner, person_operator, person_viewer, token_agent and concierge: allowed, allowed_with_passkey, needs_approval, draft_only or never |
| `scope` | The token scope that lets a token ask for it, or none |
| `approval_binds_to` | What a confirmation or approval covers: the exact act, the preview, the expanded effects of a scene, a task, a grant, or the forgetting scope |
| `phase` | Phase 1 to 8, after-1, later, or a gate of [15 §12](15-safeguards.md#12-gates-for-memory-and-house) |
| `source` | The page and section it comes from |
| `channel` | Optional: browser only, or machine only (the `led` command) |
| `space_bound` | Optional: Memory rights follow the space's owner, not the account role |
| `open_question` | Optional: a contradiction or gap, and the stricter choice made |

## Effects and class

Each effect tag has a lowest class. Changing only LED's own records, drafts, narrowing, revoking, pausing and sending to a destination already registered are low. Changing who is told, watching less, interrupting a service, changing reach, changing software, writing a secret and closing the house are medium. Exposing publicly, granting access, opening a Memory space, adding an outside destination, changing where a credential goes, revealing a secret, deleting data, allowing more spending and opening the house are high. The full list is in the header of the file.

An action's class is the highest floor among its effects, raised where [02](02-identity-access.md#policy), [12](12-inventory.md) or [15](15-safeguards.md) says more. **Derived** means the class is worked out per request from what it sets or starts: scenes, automations, jobs, pipelines, route roll-backs, approvals, and settings that can go up or down (a shorter retention deletes, a longer one does not). For a derived action the `who` values hold for its lowest class; a higher result brings the rules of [02](02-identity-access.md#policy) on top.

## Counts

226 actions. 14 are declared irreversible.

| Domain | Low | Medium | High | Derived | Total |
|---|---|---|---|---|---|
| Estate (core) | 19 | 13 | 7 | 5 | 44 |
| Reception | 12 | 5 | 0 | 1 | 18 |
| Infrastructure | 5 | 6 | 6 | 3 | 20 |
| AI | 21 | 8 | 8 | 1 | 38 |
| Studio | 5 | 0 | 1 | 1 | 7 |
| Security and privacy | 9 | 7 | 24 | 0 | 40 |
| Knowledge and records | 9 | 0 | 1 | 2 | 12 |
| Memory | 12 | 0 | 14 | 4 | 30 |
| House | 2 | 2 | 3 | 5 | 12 |
| Lounge | 5 | 0 | 0 | 0 | 5 |
| **All** | **99** | **41** | **64** | **22** | **226** |

## Open questions

Where the pages contradict each other or are silent, the stricter option was chosen. Any of these can be changed.

| Action | Question | Choice made |
|---|---|---|
| (all) | 02 does not say what an operator may do beyond "daily work" | An operator may do high acts on things (hosts, house) with passkey, never acts on access, secrets, data policy, exposure, modules, restore or upgrade |
| `module.register` | 15 §8 says a person confirms, not which role | Estate owner only, with passkey |
| `module.enable` | No page classes it | Derived from tier and data class; owner only |
| `module.disable` | No page says who | Owner only, with passkey, since it can silence safety signals |
| `notification.channel.add` | No page classes it | High, owner only: a new outside destination |
| `backup.restore` | Can a restore be undone? | Declared irreversible |
| `led.upgrade` | 07 names upgrade and roll back without class or place | High, owner only, from the machine |
| `estate.description.import` | 07 imports into the register; 15 §11 says nothing changes until a person accepts | Import only stages; each item is accepted |
| `thing.retire` | No page names removing a thing | A retire that keeps history, medium; no hard delete |
| `responsibility.set` | No class; 13 says the Concierge cannot decide who is told | Medium, Concierge never |
| `signal.safety.close` | 15 §7 says a signed-in person; the table would allow a token with approval | People only |
| `approval.grant` | 02 Approvals: passkey for medium and high, no role; table: owner only with passkey | Owner only, always with passkey, browser only |
| `host.updates.install` | 12 says M, but there is no undo | High, irreversible |
| `job.run_now` | 12 says L or M per job; 15 §2 has the rule for pipelines only | The pipeline rule for jobs too |
| `route.apply` | The table allows a token with approval; 02, 03 and 05 say applying is a person's act | No token; the agent's preview is the draft |
| `agent.register` | No class | Medium, people only |
| `agent.enable` | No class | High: it gives access back |
| `thread.post` | 04's Concierge scope list has no `hub:post` | Concierge never posts |
| `thread.members.add` | No class; access is high in 02 | High to add, low to remove |
| `conversation.delete` | No class; deleting data is high | High, irreversible |
| `pipeline.rerun` | 12 says M with a deploy step; 15 says high | High (15 decides) |
| `pipeline.steps.declare` | No class | High, owner only: it lowers later re-runs |
| `account.password.change` | No class | High with passkey, own account |
| `account.recovery.use` | Recovery cannot ask for the lost passkey | The machine or a printed code takes its place |
| `token.issue` | Operator not mentioned | Owner only, with passkey |
| `token.delegate` | High acts never by token, yet tokens may delegate | A separate low action, never wider than the holder |
| `vault.token.issue` | Passkey asked only for `read:*` | Every vault token issue is high |
| `vault.secret.reveal` | May an operator see secrets? | Owner only for reveal, edit, grants and consumers |
| `vault.secret.set` | Is a replaced value kept? | Declared irreversible |
| `vault.entry.put` | Medium by token needs approval; a vault write grant writes directly | The grant is the standing approval |
| `vault.secret.delete` | Not named | Listed as high and irreversible |
| `document.edit` | Who writes to a source file outside LED? | Only text LED holds |
| `note.delete` | Notes can be deleted; deleting is high | Delete hides with history (low); removal for good is forgetting |
| `memory.space.open` | A viewer is read only; any space owner opens their own space | A viewer may open, not change |
| `memory.space.member.add` | How one joins a shared space is not said | Every current member confirms with passkey |
| `memory.contact.merge` | No class or undo | High, irreversible until the Memory design has an unmerge |
| `house.close` | 11: the Concierge never operates a lock; 15 §12: only opening | Concierge never, both directions |

## Not offered

LED has no action for these. The file lists each with its source.

- **Anything whose effects cannot be read**: a script, a nested automation the adapter cannot expand, a pipeline or job whose steps are not declared. LED links to the system that owns it.
- **A general command runner** or free-text command, for any worker.
- **Editing** the logbook, audit entries, measured facts, or automations and scenes (they are written in the home system). Camera images and changes to pull requests stay at their own system.
- **Editing the policy table at runtime**: it is generated from this file and changes only with a release.
- **Widening** a token or grant, or lengthening its life. Widening is a new grant.
- **Lowering** a safety signal's floor or lengthening its timers.
- **Opening another person's Memory space**, inviting someone into a personal space, bulk export of Memory, or opening other people's data to an outside provider.
- **Publishing** LED's own interface, or routing to LED's internals or the vault.
- **The Concierge messaging** anyone outside LED.
- **Removing** a standalone repository: done outside LED on an explicit go.
