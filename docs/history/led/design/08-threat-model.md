# 08 Threat model

[Back to the design index](README.md)

This page says what LED defends, against whom, and where its promises stop. A promise that the mechanisms do not carry is worse than no promise.

## What is worth protecting

1. **Secret values** in the vault, and the vault master key.
2. **Exposure**: which local services can be reached from the private network or the internet.
3. **Authority**: who may sign in, which tokens exist, what the Concierge may do.
4. **Truth**: that what LED shows about the estate is what the sources reported, and that the record of who did what is intact.
5. **Availability**: that the owner can reach LED and that a dead LED is noticed.
6. **Privacy**: inventory, logs, messages and prompts stay on the estate unless the owner sent them somewhere.

## Who might attack, and from where

| Actor | Starting point |
|---|---|
| Someone on the internet | Nothing. LED's interface is not published |
| A device on the private network | Can reach LED's HTTPS front, without credentials |
| An agent with a token | Its scopes; possibly misled by text it read |
| A stolen token | That token's scopes until it expires or is revoked |
| Hostile content | Text in logs, web pages, messages or tool results that a model reads |
| A compromised gateway | Code execution as the `led` user: the web application, its database, every session and gateway token |
| A compromised worker | That worker's own power and data |
| Another local user or process on the machine | Loopback and the file system as that user |
| Root on the machine | Everything. Out of scope: LED does not defend against root or a compromised kernel |

## What each layer stops

| Threat | What stops it | What remains |
|---|---|---|
| Sign-in guessing | Memory-hard password hash, required passkey, limits per device address, private network only | A weak password plus a stolen passkey device |
| Cross-site requests, session theft | Host-bound Secure cookies, exact-origin checks, form tokens, strict content security policy, no third-party scripts | A script-injection bug in LED's own pages; reduced by the policy and by not rendering untrusted HTML |
| A stolen gateway token | Scopes, expiry, no high-class actions on any token, approval in a browser for medium, revocation with epochs | Whatever read and low-class reach that token had, until it is noticed |
| A stolen vault token | Exact folders or consumers, expiry, vault-side audit of every read | The values that token could read. Rotate them |
| Prompt injection into an agent or the Concierge | Text carries no authority; typed actions on registered objects; the policy table; no secrets, access or exposure in reach of any model | A misled agent can still do what its own scopes allow. Keep scopes narrow |
| **Compromised gateway** | It holds no vault key and never sees a vault token or value; it cannot mint or widen vault grants; it cannot make a worker act without a passkey signature over the exact act; workers journal and audit on their own; audit heads are checkpointed outside | It can read and alter everything in the gateway database (inventory, threads, tasks, gateway tokens), impersonate agents towards the gateway, show false status, deny service, and, while the owner is confirming something, try to pass a different act of the same kind for signature. It cannot read secrets at rest |
| Compromised collector | Read-only user, fixed list of what each adapter may open, no secrets beyond its adapters' consumers, cannot write except observations for its registered sources | False observations for its own sources; whatever its read rights expose |
| Compromised concierge process | No network, no keys, one token with listed scopes | Misleading answers; proposals the owner must still approve |
| Compromised egress worker | Sees provider credentials in use and the content sent to providers; destinations are pinned | Those provider credentials and that traffic. Rotate the keys |
| Compromised proxy worker | Cannot read the vault or the gateway database | Can change exposure. This is why its code is small, its changes are journaled, and public exposure is alerted on from outside |
| Compromised vault worker | — | All secrets. This is why it is the smallest part, has the fewest dependencies, runs alone, and listens only on a socket behind the front |
| Secrets sent to the wrong place | Consumers bound to an exact entry and destination; destination changes are confirmed acts; no redirects; private and link-local destinations refused for provider calls | A provider that is itself compromised |
| Probes used to reach internal services | Adapter kinds with fixed reach; no arbitrary URLs from messages or agents; LED's own sockets and the vault are never valid targets | — |
| False health | Source authority per resource, receipt time, freshness ceilings, replay and future-time refusal, disagreement shown | A source that lies about its own resource |
| Tampering with history | Hash chains per process plus outside checkpoints | Changes between two checkpoints by an attacker who also controls the process; detectable at the next comparison only if the checkpoint store is out of reach |
| LED down unnoticed | Outside heartbeat receiver alerts on silence | Both down at once |
| Data leaving through a model provider | Per-provider data policy, redaction before the call, "local only" marks, a log of categories sent | What the owner allowed to be sent |
| Backups | Encrypted bundle; vault key never inside; restore tested | A leaked bundle plus a leaked bundle key exposes everything except vault values |
| Other local users | Private socket directory with peer-user checks, strict file modes, loopback-only listener behind the front | A local user who can become one of LED's service users |

## The personal database

Added on 5 December 2026 with the [Memory domain](11-domains.md#the-memory-domain-in-short), and corrected after the second review: the mechanisms are in [15 Safeguards](15-safeguards.md).

The personal database holds what an attacker needs to impersonate, pressure or embarrass a person: identity documents, health, money, messages, and other people's data. A secret can be rotated after a leak; a life cannot.

| Threat | What stops it |
|---|---|
| A stolen browser session, or a taken-over gateway, copies the archive | Only `led-memory` reads the archive. It opens a space on the owner's passkey, which it verifies itself, and keeps read budgets the gateway cannot raise. What remains: while a space is open, an attacker in the gateway can read as that person, up to the budget |
| An agent with a token reads far more than its task needs | Scope per collection or topic; answers as passages, not files; limits per token; every read logged; unusual volume raises a signal |
| A model provider receives intimate data, directly or inside a summary | Default deny for every provider outside the estate. The class travels with derived content as a label set by the worker that produced it; the egress worker checks that label and refuses content without one. A conversation is as restricted as the most restricted thing it read |
| Text inside a mail or document instructs an AI that reads it | Archive content is always data. The Concierge and agents receive it marked as untrusted, and no action can be approved from inside it |
| One owner reads another's space | Spaces are separated in storage and in the policy table; the Concierge answers with the asker's rights only |
| A wrong or planted "fact" steers later decisions | Every fact has a source and a confirmed mark; AI proposals stay unconfirmed until a person accepts them |
| Forgetting that does not forget | Lineage from every derived entry to its source, a durable deletion job, and a list of forgotten items that blocks re-import, re-index and restore ([15](15-safeguards.md#5-forgetting-is-a-protocol)) |
| A scene or automation hides an unlock or a disarm | Actions are classed by their effects; unknown effects are refused ([15](15-safeguards.md#2-actions-are-classed-by-what-they-cause)) |
| A source that may raise signals uses them to make an agent act | A signal gives no orders ([15](15-safeguards.md#6-a-signal-does-not-give-orders)) |

What LED does not promise here: that data already sent to a provider with the owner's consent can be recalled, or that a backup made before a "forget" is clean before it expires.

## What LED does not promise

- Protection against root, a compromised kernel, or physical access to the machine.
- That a value an agent was allowed to read can be taken back.
- That a model's answer is correct. It promises that every factual claim links to its source and time.
- Exactly-once effects outside LED. It promises journals, operation IDs and an honest "needs reconciliation".
- That a gateway compromise is harmless. It promises that secrets at rest, vault grants and exposure changes need more than the gateway.

## Review

This model is reviewed at every phase gate against what was actually built, and independently before the first beta. A new module, adapter kind, delivery adapter or public surface adds its own rows before it ships.
