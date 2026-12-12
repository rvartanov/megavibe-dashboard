# 10 Review record

[Back to the design index](README.md)

## How this design was made

- Written on 5 December 2026 by Claude (Anthropic), on a brief, from: the four repositories as they stood that day; a full reading of the code of Laddy and Secrets Service; an inventory of what the maintainer's existing dashboard shows and how; the MegaVibe design system; and the interface decisions made in VibeSynergy in the weeks before.
- Evaluated independently the same day by Codex (the Astra model, read-only), asked for a critical review without praise. Its verdict on the first draft: "not ready to freeze. Its strongest security guarantees exceed the mechanisms described."
- This version is the draft after that review. A review is advice; each finding below was weighed and either adopted, adopted in part, or declined with a reason.

## Findings and what was done

| # | Finding | Decision | Where |
|---|---|---|---|
| 1 | The claim that a compromised gateway cannot reach secrets was false: the gateway saw vault bearer tokens and could replay them; workers' copies of grants had no trusted update path | **Adopted.** Secret-bearing traffic no longer passes through the gateway: the vault has its own listener, its own token kind and is the only authority for its grants. Vault tools were removed from MCP. The remaining exposure is stated plainly | [01](01-architecture.md#process-layout), [02](02-identity-access.md#tokens), [05](05-api-mcp.md), [08](08-threat-model.md) |
| 2 | A five-minute confirmation per act class is too broad and does not bind to what is being confirmed | **Adopted.** One passkey signature per act, over a single-use nonce and a digest of the exact act, verified by the worker against a passkey it enrolled itself. The limit of a passkey (it cannot display what is signed) is stated, with the mitigations | [02](02-identity-access.md#fresh-confirmation-for-sensitive-acts) |
| 3 | Authorization rules contradicted each other (action wildcard, Concierge scopes, "nothing runs" versus task creation, a single owner unable to approve) | **Adopted.** One policy table from which checks and tests are generated; no wildcard; drafts defined; approval separated by channel, not by person | [02](02-identity-access.md#policy), [04](04-concierge.md#modes) |
| 4 | Consistency across processes was asserted, not designed | **Adopted.** Durable operation IDs and journals in every worker, "needs reconciliation" as an explicit outcome, revocation by epochs with acknowledgements and fail-closed workers | [01](01-architecture.md#process-layout), [02](02-identity-access.md#tokens) |
| 5 | The broker and collectors lacked destination confinement; the Concierge "never receives a secret" contradicted its provider credentials | **Adopted.** Consumers are bound to an exact entry and destination; a separate `led-egress` worker makes all outbound calls; the concierge process has no network and no keys; adapters have fixed reach | [01](01-architecture.md#process-layout), [03](03-modules.md#using-a-secret-without-seeing-it), [04](04-concierge.md) |
| 6 | Backup, audit and migration promises came too early and lacked protocols | **Adopted.** A snapshot protocol with a shared marker; audit heads checkpointed outside; restore on a clean machine as a gate from phase 1 and before any real secret moves; cut-over and way-back with handling of later writes | [01](01-architecture.md#storage), [07](07-migration-roadmap.md) |
| 7 | Observations could produce false health | **Adopted.** Source authority per resource, receipt time, freshness ceilings, refusal of replayed and future-dated facts, visible disagreement, grouping limited to declared dependencies | [03](03-modules.md#observations) |
| 8 | Release gates contradicted phase contents (heartbeat, rollback, private access before the proxy module) | **Adopted.** A bootstrap ingress in the installer; heartbeat, backup, restore, upgrade and rollback in phase 1; gates written as pass or fail | [01](01-architecture.md#how-led-is-reached), [07](07-migration-roadmap.md#phases-and-gates) |

On the decisions:

| Decision | Reviewer | Result |
|---|---|---|
| D1 front door plus workers | Agree, if workers own enforceable authority | Kept, with findings 1 and 4 |
| D2 SQLite first | Agree; specify contention, full disk, retention; migration is not free | Kept; those points added |
| D3 password plus passkey | Disagree as first written (required versus recommended, recovery undefined) | Passkey required; recovery journey written; per-act confirmation |
| D4 OAuth for cloud clients later | Agree; a public MCP surface needs its own threat model and tool list | Kept; added |
| D9 Concierge autonomy ladder | Disagree: two levels overlapped | Replaced by four modes with defined pause behaviour |

On the interface:

| Point | Decision |
|---|---|
| Five homes, five tabs and a full header strain a 320-pixel Dutch screen | **Adopted**: label length limits, a tested fit, a defined overflow, a slimmer phone header |
| Routes, agents and activity appeared in several homes | **Adopted**: one page per thing, one Activity with filters |
| Remembered tabs and one-open accordions hinder predictable navigation and comparison | **Adopted in part.** Both are VibeSynergy decisions made on purpose, and LED keeps them for the family's sake. Limits added: a direct link always wins, Reception always opens on Now, and comparison views are tables with "open all" |
| Full-screen chat needs back navigation, kept drafts, visible outcomes | **Adopted** |
| Secrets and new tokens need different wording | **Adopted** |
| "One caveat at most" must not apply to safety | **Adopted** |

Missing parts that were added: the [threat model](08-threat-model.md); the supported [resource envelope](01-architecture.md#what-led-needs-to-run); the [lost-device journey, first run and daily-use scenarios](09-journeys.md).

On scope: the reviewer advised proving one useful read-only installation before LED takes on any operational power. **Adopted**: phase 1 is read-only and includes backup, restore, upgrade and rollback; the vault moved behind the complete Estate; the extended artwork set and long history moved later.

## Added after the review

[11 Domains and modules](11-domains.md) was written after the review, on request for a domain division, full modularity and LED as the base without AI. It changes how the interface is organised, not the security design. [12 Inventory of objects](12-inventory.md) and [13 Signals and notifications](13-signals.md) were added the same evening. On a question the House domain (home automation) and the Memory domain (the personal database) were added to 11 to 13, with a section in the threat model, and [14 Landscape](14-landscape.md) records a survey of existing products. None of the four has been reviewed independently, and the survey rests on public comparison articles and project pages, not on running the products.

## Second review, 5 December 2026

Documents 11 to 14 and the new threat-model section were reviewed by Codex (Astra, read-only) with a standing permission for a review after a large round of changes. Verdict: "Not ready to freeze." Fifteen findings, nine high. All were adopted; the mechanisms are in [15 Safeguards](15-safeguards.md).

| # | Finding | Decision |
|---|---|---|
| 1 | House: a scene or automation could unlock or disarm at low risk | Adopted: actions classed by effect, unknown effects refused, approval bound to the revision ([15 §2](15-safeguards.md#2-actions-are-classed-by-what-they-cause)) |
| 2 | Memory: "no bulk path" did not hold against a taken-over gateway | Adopted: a guarding worker, opening by passkey, read budgets; the remaining exposure stated ([15 §3](15-safeguards.md#3-memory-has-its-own-guard)) |
| 3 | Responsibility and authorization were mixed; signals bypassed access checks | Adopted: three separate concepts; access checked before routing, search, counts and events ([15 §1](15-safeguards.md#1-three-things-that-were-mixed-up)) |
| 4 | Data classes had no enforcement for derived content | Adopted: precedence, inheritance through labels, conversation-level restriction, local models under the same rules, other people's data ([15 §4](15-safeguards.md#4-data-classes-travel-with-the-data)) |
| 5 | Forgetting was a report, not a mechanism | Adopted: lineage, durable jobs, a list of forgotten items ([15 §5](15-safeguards.md#5-forgetting-is-a-protocol)) |
| 6 | A signal turned into an agent task was an execution trigger | Adopted: information or draft by default; standing rules approved by the owner ([15 §6](15-safeguards.md#6-a-signal-does-not-give-orders)) |
| 7 | Safety signals could be delayed, lowered, muted or buried | Adopted: a fixed safety category ([15 §7](15-safeguards.md#7-safety-signals)) |
| 8 | The module contract equated "changes nothing" with "safe" | Adopted: two axes, exact switch-off behaviour, a registration gate ([15 §8](15-safeguards.md#8-modules-stated-more-exactly)) |
| 9 | Action classes undermined the policy (roll-back, pipeline re-run, agent scopes) | Adopted, with a full action catalogue as a phase 0 deliverable |
| 10 | The domain division was not shown to be complete or free of overlap | Adopted: one identity per thing, two linked things for two purposes, a table of hard cases ([15 §9](15-safeguards.md#9-where-things-live-the-hard-cases)). The grouping (Estate and Private), the two sorts of domain (thing and view) and the name Lounge were then decided; these are in 11 and have not been reviewed |
| 11 | Daily phone use was only navigation; search was placed inconsistently | Adopted: search in the header everywhere; six flows as acceptance tests ([15 §10](15-safeguards.md#10-daily-use-on-a-phone-flows-that-must-pass)) |
| 12 | Repository files and container labels could become authority | Adopted: suggestions only, staged, accepted by a person |
| 13 | Scorecards, imported monitors, intended state and outside checks lacked rules | Adopted as advised |
| 14 | The survey could not carry architectural expansion or uniqueness claims | Adopted: L10 deferred, L11 removed from this design, L12 conditional, the claim softened |
| 15 | Memory and House changed security scope without gates; phases were spread over pages | Adopted: separate gates, one place in the roadmap, irreversible actions supported |

## Third review, 5 December 2026

Document 15, and in document 11 the two groups, the two sorts of domain and the name Lounge, were reviewed by Codex (Astra, read-only): the one review allowed after a large round of changes. Verdict: "Not ready." Fifteen findings, ten high. All were adopted, two in a narrower form than advised.

| # | Finding | Decision |
|---|---|---|
| 1 | The action catalogue is a phase 0 deliverable and did not exist | Adopted: written as [policy/actions.yaml](policy/actions.yaml) with [16](16-action-catalogue.md), and made part of the phase 0 gate. One file, later the source of the generated checks, so it is not written twice |
| 2 | Memory content copied into chats, notes and signals lay in the gateway's database | Adopted: such content is stored by `led-memory`; the gateway keeps a reference ([15 §3](15-safeguards.md#3-memory-has-its-own-guard)) |
| 3 | A label next to loose text can be swapped | Adopted: content travels by reference and `led-egress` fetches it from the producing worker and keeps the class of each conversation ([15 §4](15-safeguards.md#4-data-classes-travel-with-the-data)) |
| 4 | Opening a space, agent grants and shared spaces had no determinate rules | Adopted: a matrix enforced by the worker ([15 §1](15-safeguards.md#1-three-things-that-were-mixed-up)) |
| 5 | "Unknown is medium" for pipelines; approval bound to one revision only | Adopted: an undeclared pipeline is not run from LED; approval is bound to the whole expanded set of effects and compared again when it runs |
| 6 | The list of forgotten items could be rolled back by a restore, and matched on identifiers only | Adopted: an append-only ledger with content digests, copied outside, merged on restore, with a barrier during deletion. The remaining limit is stated ([15 §5](15-safeguards.md#5-forgetting-is-a-protocol)) |
| 7 | A notification cannot both say everything and hide detail on a locked phone | Adopted: disclosure per channel; the promise of a self-contained alert is narrowed to public and private things ([15 §10](15-safeguards.md#10-daily-use-on-a-phone-flows-that-must-pass)) |
| 8 | Read budgets had no numbers and could be multiplied by sessions and tokens | Adopted in part: counted per reader and per space, with default numbers and a bounded promise. The final numbers are set with measurements at the Memory gate, since no archive has been measured yet |
| 9 | Safety signals: no answer to a lost first event, no timings, no rule for who may close | Adopted: state is also read every minute; default timers; only a signed-in person closes; pass lines with maximum delays ([15 §7](15-safeguards.md#7-safety-signals)) |
| 10 | A privacy rule hung on the groups, which are not in the model | Adopted: groups are headings only; defaults belong to the domain and stricter fields win |
| 11 | "Every kind lives in a thing domain" contradicted the kinds owned by view domains | Adopted: the wording in [11](11-domains.md#two-sorts-of-domain) is corrected; the inventory is the one list of kinds and homes |
| 12 | "One identity per real thing" against "two things"; a runbook quoting a record | Adopted in part: one identity per registered thing; a runbook links and does not quote, so no mechanism for protected quotations is needed |
| 13 | Switching a module off contradicted the "needs checking" outcome and left forgetting without an executor | Adopted ([15 §8](15-safeguards.md#8-modules-stated-more-exactly)) |
| 14 | Lounge and House were still listed as display modules | Adopted: House has a worker from its first page. Lounge stays a display module: its feeds are public and what a person read is kept in the core as personal data. The rule in 15 §8 is narrowed to intimate data and household data |
| 15 | Several promises had no gate and no pass line | Adopted: [15 §13](15-safeguards.md#13-where-each-promise-is-proven), the supported phones, and what is shown of a collection before `led-memory` |

The changes made for this third review have not been reviewed again. Three reviews in one day each ended in "not ready", each time on parts further from the first build. The decision taken: what phase 1 builds (the core, the register, sign-in, the policy file) rests on the pages reviewed twice; Memory and House each get their own detailed design and their own independent review before their first gate.

Phase 0 was approved the same day, with two changes made after the review: forgetting got an undo window and a deliberate way back from a backup, since "sometimes you forget something by accident"; and what a notification shows on a phone became each person's choice per domain and channel, with neutral as the default for private domains.

The roadmap was checked against principle 12 the same day ([07](07-migration-roadmap.md#checked-against-build-once)), and the `led` palette was seen on real screens ([06](06-interface.md#seen-on-screens)).

## Not yet reviewed

- The changes made after the third review, and the action catalogue, have had no independent pass.
- The artwork direction has not been seen on real screens. The palette has, on one sample page only.
- Statements about what model providers and MCP clients support are deliberately general. Each is to be verified against official documentation and on the real account at the moment it is built.
