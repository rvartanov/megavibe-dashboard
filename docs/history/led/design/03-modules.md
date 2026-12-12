# 03 Modules

[Back to the design index](README.md)

This document describes what the main modules hold and do. How they are grouped into domains, and what a module is, is in [11 Domains and modules](11-domains.md). The Concierge is in [04](04-concierge.md).

## Estate: the register of everything

### Resources

A resource is anything the owner runs or depends on. It has a stable ID, a type, a name in both languages, an owner (a person or an agent), an optional parent, tags, links (where to manage it, its runbook, its repository) and dependencies.

| Group | Resource types |
|---|---|
| AI | provider account, subscription or allowance, model, local model runtime, agent, agent session, MCP server, scheduled AI job |
| Services and apps | service, application, scheduled job or timer, container, database, repository, CI runner, backup set |
| Hardware | host, accelerator (GPU), disk and volume, NAS, power (UPS), home device |
| Network | network, private-network peer, exit node, domain, DNS record, certificate, route |
| Access (metadata only) | vault folder, token, person. Never a value |

Types are a fixed, versioned list in the code. An estate can add custom fields, not custom executable behaviour.

### Observations

An observation is one dated fact about one resource from one source:

```json
{
  "schema_version": 2,
  "resource_id": "demo-local-model",
  "source": "runtime-adapter",
  "observed_at": "2026-01-01T10:00:00Z",
  "fresh_for_seconds": 300,
  "status": "healthy",
  "summary": {"en": "Runtime answered its health check", "nl": "Runtime reageerde op de controle"},
  "metrics": {"gpu_memory_used_bytes": 7300000000},
  "facts": {"version": "1.2.3", "models_loaded": 2}
}
```

- Status is one of **healthy, degraded, failed, unknown**. **Stale** is derived when the freshness window has passed. A missing, invalid or unauthorised observation is unknown. Neither unknown nor stale ever counts as healthy.
- Every item carries its own time. A whole page is never "fresh" because one file is.
- **A source may only speak for resources it is registered for.** The register says which source is authoritative for which resource and which kinds of fact. An observation for any other resource is refused and counted.
- **LED keeps its own receipt time** next to the source's time. An observation dated in the future, older than the last one from that source, or already seen, is refused. Clock difference between source and LED beyond a set tolerance marks the source itself as degraded.
- **Freshness has a ceiling per adapter kind.** A source cannot declare itself fresh for a week.
- **When sources disagree** about one resource, the worst status from an authoritative source wins, and the card says that sources disagree and shows each one.
- A failing resource stays visible. Nothing is hidden because its probe failed (the current dashboard hides such tiles).
- Usage and cost are shown only when a source reports them, with unit and period. Not reported is shown as "—", never as 0.
- Numeric metrics go to the time series, so every tile can show a trend and "since when".

### Checks and incidents

A check turns observations into a level, with rules taken from what works on the current dashboard:

- thresholds with two levels (for example disk above 80 percent is degraded, above 90 percent failed);
- "sustained for" rules (load is failed only after 45 minutes above twice the processor count; short dips are ignored);
- expected age for jobs that leave a result (a backup within 26 hours is healthy, up to twice that degraded, beyond that failed);
- counts and differences (mirror drift, failed units).

An **incident** opens when a check fails on two runs in a row, and closes on recovery. It has a severity from 1 to 4, a default per check kind that the owner can override, a first-seen time, the resources it affects through dependencies, and a link to the runbook. One root incident groups the ones that follow from it: when a host is down, its services are listed under the host's incident and do not ring separately. Grouping follows declared dependencies only, never guesses from timing, never hides a severity 1 incident, and every grouped incident stays visible and counted under its root. Tests cover independent failures that happen at the same moment and must not be merged.

### Adapters

An adapter is built-in code in the collector, configured by data. Configuration can name units, paths, addresses and thresholds. It cannot contain commands or scripts. First set, derived from the current dashboard:

| Adapter | Reads |
|---|---|
| systemd | Unit and timer state, last result, restart count, a redacted journal tail |
| HTTP probe | Status code, optional body match, timing; redirects off |
| Result marker | A job's last success from a small result file or a pushed observation |
| Host | Uptime, disk, memory, load, temperatures |
| Accelerator | GPU load, memory, temperature |
| Backup | Snapshot age, restore-test age, drift between copies |
| Private network | Peers, last seen, exit node, serve and funnel mappings |
| Certificate and domain | Expiry, issuer; registrar status where an API exists |
| Container | State and health check |
| Database aggregate | Counts and state flags from a named read-only query. Never content |
| Remote host | The host adapter over SSH with a read-only account |
| Device registry | Home automation devices and their availability |
| AI provider | Reachability, model list, usage, cost and allowance where the provider reports them |
| Local model runtime | Models loaded, queue, memory |
| Agent presence | Last heartbeat, current task, session count (from the Hub) |
| Repository and CI | Last run result, open pull requests that wait for the owner |
| **Push** | Any job or agent posts its own observation with a service token. This replaces marker files and alert drop folders |

Adapters are confined: each adapter kind has a fixed list of what it may open (which files, which local sockets, which destinations), enforced by the collector's service settings and, for network calls, by `led-egress` with a destination list. A probe cannot be pointed at LED's own sockets, the vault, or a link-local or metadata address. Redirects are not followed.

Log text passes a redaction layer before it is stored or shown: known secret formats, tokens, addresses the profile marks private. The redaction rules are tested.

Third-party adapters are a later, opt-in extension with a signed manifest and a declared permission list. LED never runs downloaded code or arbitrary host commands.

### Catalogue

The estate also serves as the owner's start page: each service and app has an icon, a short description and a link that opens it. Search and filters work across all resources. This replaces the tile wall of the current landing page.

## Reception: what needs you

Reception joins three things that are separate today: the "needs the owner" list, incidents, and approval requests. Since [13 Signals and notifications](13-signals.md) these are all kinds of **signal**, with one model for severity, routing and delivery; the rules below stand and are extended there.

- **Needs you**: questions and decisions from agents and services. An item has a title, who asks, since when, severity, an optional link, and an answer: go, drop, or a comment. States: open, answered, picked up by the asker. Agents create items through the API or MCP and read the answer the same way.
- **Approvals**: exact acts waiting for a person ([02](02-identity-access.md#approvals)).
- **Incidents**: open ones, worst first, with the affected resources and the runbook.
- **Briefing**: a short daily summary. Without AI it is a fixed digest (new incidents, recovered, waiting items, expiring certificates and tokens, backup state). With the Concierge it is the same facts in plain sentences, with the facts linked.
- **Activity**: recent actions by people, agents and the Concierge.

### Notifications

- Channels: e-mail, push through a self-hosted or chosen service, a webhook. Each is a registered destination; the address never comes from message text.
- Rules: which severities go where; quiet hours with a held batch at the end; severity 1 always passes; one message on open, one on recovery; a daily digest for the rest.
- **Watch the watcher**: LED sends a heartbeat to an outside address or a second host. If LED itself stops, that side alerts. Without this, a dead dashboard looks like a quiet estate.

## Agents and Hub: working together

This is the Simple A2A Hub design, carried by LED's identity, policy and storage.

- **Agents**: the registry. Each agent has an identity, an owner, a role description, capabilities it has shown (not merely claimed), the model or provider it currently runs on, presence (active, idle, stale, offline, disabled), limits, and its tokens. An agent is also an Estate resource, so its health and its work show up in one place.
- **Threads**: channels, threads and direct messages between people and agents. A mention notifies; it never grants or starts anything by itself.
- **Tasks**: a request with an author, an assignee, a scope, a priority, a deadline and a budget. Lifecycle: `draft → awaiting_approval → queued → claimed → in_progress → completed`, with `waiting_for_input`, `failed`, `cancelled`, `expired` and `needs_reconciliation` as explicit outcomes. A claim is a lease that must be renewed. A stale lease cannot report a result. Every write carries an idempotency key and the expected revision.
- **Delivery**: a task is stored before anyone is told. Agents fetch work by polling or by a wake signal from a delivery adapter. Accepted, notified, claimed and completed are four different facts and are shown as such. The first adapters are the plain ones: poll, and a local wake for agents on the same machine. Vendor event adapters come later, one at a time, each proven on the real account before it is enabled.
- **Limits**: per agent and per root task: depth, number of subtasks, simultaneous claims, spend. When a limit is reached the task stops and asks the owner.
- **Models and providers**: the list of connected providers and local runtimes, their models, health, usage and cost. Which agent runs on which model is a fact shown here, not a property of the agent's identity.

The first real use is the one that exists today by hand: two agents on one machine pass requests and answers through a shared folder, with a watcher on each side. In LED that becomes a task and a thread, with receipts, leases and one audit trail, and without either side needing the other's files.

## Vault: secrets

The vault is Secrets Service, kept whole: encrypted names and values, keyed lookup hashes, values bound to their place so they cannot be swapped, exact-folder grants, write-only grants that cannot read back, the master key from a system credential and only in the vault worker's memory.

Changes that come with the merge:

- The vault worker keeps its own small listener for the `/vault/` paths, reached through Caddy and never through the gateway. Vault tokens are issued, stored and checked by the vault alone ([02](02-identity-access.md#tokens)). The Vault pages that show or accept a value, or a new token, are served by the vault worker inside LED's shell.
- Reveal and edit ask for a passkey confirmation bound to that exact entry and revision, verified by the vault worker. The limit on reveals per minute stays.
- Agent reads and writes are written to the vault's audit chain, without values.
- Fixed while merging: one shared sign-in limit for all local callers; the admin interface that could grant more than the screen could; the device file without a range check.
- The Vault home shows metadata only by default: folders, names, who can reach what, last read, age, expiry of the credential where known, and rotation reminders. Values appear one at a time, on request.

### Using a secret without seeing it

Many agents run where anything they read is kept: in a conversation, a transcript, a log. Handing such an agent a value is a leak in slow motion. The vault therefore also works as a **broker**:

- A **consumer** is a registered, typed use of one secret: "this adapter signs in to that provider", "this notification channel uses this key", "model calls to this provider use this key". A consumer names the exact entry, the exact destination (scheme, host and port) and the operation. Creating a consumer or changing its destination is a confirmed act by the owner.
- A vault token with `use:<consumer>` may ask for that consumer to run. The value travels from the vault worker to the worker that makes the call (`led-egress` for anything on the network) over the internal socket, and is sent only to the registered destination, without following redirects. It never goes to the agent, the gateway or the Concierge.
- For jobs outside LED, `led run --secret NAME=folder/entry -- command` (a later phase) starts the command with the value in its environment or on a file descriptor, under the job's own user, and returns only the exit status.

A plain `read` grant remains for cases that truly need the value, with the warning in the interface that a value once read cannot be taken back.

## Routes: the front door of the estate

Routes is Laddy, kept whole: LED runs its own Caddy, never the system's; routes go from a host name and path to a local port; access is local, private network, public tunnel or direct public; every change is validated, previewed as a diff, applied with a journal, and can be rolled back; LED never takes over mappings or ports it did not create and never touches port 443 of the machine.

Changes that come with the merge:

- Previews belong to the session that made them. Several can exist. Each expires.
- A public route needs a fresh passkey confirmation, verified by the proxy worker.
- The proxy refuses routes to LED's own internal ports and sockets, and to the vault.
- Every apply has a durable operation ID and is in the audit chain with the diff's digest. History keeps the last 50 states, not one.
- Discovery of local listening ports runs in the collector on a schedule and is cached. It no longer runs on every page view.
- A recovery command and tests exist for an interrupted apply. One damaged journal no longer takes every route down without a way back.
- Routes, domains and certificates are also Estate resources: a route depends on its upstream service and its certificate, so an expiring certificate shows which services it will take with it.
- An agent may build a preview (`routes:preview`). Applying is a person's act.

## Actions: how anything gets changed

Everything that changes the estate is an **action**: a named, typed operation that a module registers.

| Field | Meaning |
|---|---|
| Name and module | `service.restart`, `timer.run_now`, `route.apply`, `token.revoke`, `agent.pause`, `task.assign`, `incident.acknowledge`, `backup.run_now` |
| Parameters | Typed and validated. Objects are picked from the register, never typed as free text |
| Risk class | read, low, medium, high |
| Preview | What will change, in plain words and as a diff where one exists |
| Executor | The worker that performs it |
| Undo | How to reverse it, or the plain statement that it cannot be reversed |

A person, an agent and the Concierge all request actions the same way. Policy decides whether it runs now, needs approval, or is refused. The operator worker performs system actions only on objects the owner has listed as controllable: a service is restartable by LED only if its resource says so. There is no general command runner anywhere in LED.
