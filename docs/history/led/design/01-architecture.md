# 01 Architecture

[Back to the design index](README.md)

## What we start from

- **Secrets Service** (about 2,000 lines of Python, 45 tests): a carefully hardened vault. Its storage module is reusable as it is. Its web layer and its own login are replaced.
- **Laddy** (about 2,050 lines, 53 tests): runs its own Caddy, previews and applies routes, handles Tailscale Serve and Funnel, rolls back one step. Its model, runtime and edge modules are reusable. Its web layer and its own login are replaced.
- **Simple A2A Hub**: a design only. Its task lifecycle, outbox and tool surface are kept. Its plan for a separate database server and an external sign-in service is replaced by LED's own.
- **LED so far**: a design and a synthetic read-only preview. Its resource and observation model is kept and extended.
- **The owner's current live dashboard**: about ten status areas, a "needs the owner" list, an alerter with quiet hours, and an inventory. It shows what LED must cover, and where hand-built dashboards go wrong: three overlapping lists of services, no time stamp per item, failing tiles that disappear, no history, no AI coverage.

## Process layout

Three options were weighed.

| Option | For | Against |
|---|---|---|
| A. One process with modules | Simplest to build and run | One bug in the web layer, or one misled AI tool call, reaches the vault key and the power to publish any port to the internet |
| **B. A front door plus small workers** | Only the front door faces the network and it holds no key and no system rights. Each worker keeps its own Unix user, as the vault and Laddy already require | Four to six service units and a small internal protocol to maintain |
| C. Separate apps behind single sign-on | Keeps today's isolation | Three web stacks and three interfaces remain; the API and MCP stay split; the sign-on bridge is itself new attack surface |

**Chosen: B.**

```text
 Browser ─┐            ┌─ /vault/* ─────────────────── led-vault      own user, holds the vault key
 Agents ──┼─ HTTPS ─ Caddy                                ▲
 MCP ─────┘            └─ everything else ─ led-gateway ─ sockets ─┬─ led-proxy      owns Caddy and Tailscale mappings
                              (UI, API, MCP, identity,             ├─ led-collector  read-only probes and adapters
                               estate, hub, audit)                 ├─ led-operator   allow-listed system actions
                                     │                             ├─ led-concierge  the model loop, holds no keys
                              gateway database                     └─ led-egress     calls model providers and adapter APIs
```

| Process | Runs as | Owns | May not |
|---|---|---|---|
| `led-gateway` | unprivileged `led` user | Sign-in, sessions, tokens, policy, web interface, API, MCP, estate register, hub, reception, audit | Hold the vault key, run host commands, change routes, call model providers or any other outside destination |
| `led-vault` | its own dynamic user | The vault database and the master key (from a systemd credential) | Listen on the network; reveal a value without its own check of the token or of a fresh passkey confirmation |
| `led-proxy` | a user with Tailscale operator rights | LED's own Caddy, route state, Tailscale Serve and Funnel mappings it created | Touch the system's own web server, port 443, or mappings it does not own; route to LED's own internal ports |
| `led-collector` | read-only user, with the group rights each adapter needs | Running adapters on a schedule, turning results into observations | Change anything on the host; receive secrets other than the scoped credential of an adapter |
| `led-operator` | a user with a short, explicit list of rights | Typed system actions such as "restart this listed unit" or "run this listed timer now" | Run a command that is not on its list; accept free text as a command |
| `led-concierge` | unprivileged user, no network | The model loop and chat streams | Hold any right beyond its LED token; hold a provider credential; reach the network or the other workers |
| `led-egress` | unprivileged user with outbound network | Every call LED makes to the outside: from phase 1 its own notices (Web Push, the outside heartbeat, audit checkpoints); from phase 3 also model providers and hosted adapter APIs. Each goes to a registered, pinned destination; from phase 3 with the credential the vault releases for exactly that destination | Call a destination that is not registered; follow a redirect to another host; return a credential to its caller |

Added after the second review: a worker **`led-memory`** guards the personal database in the same way the vault guards secrets, and controls in the House domain run through a worker that verifies the passkey confirmation itself. Both are specified in [15 Safeguards](15-safeguards.md) and exist only from their own gates onward.

Rules between processes:

- Workers listen on Unix sockets in a private directory. Each side checks the peer's Unix user. There are no network listeners except the gateway on loopback and Caddy.
- **Secret-bearing traffic does not pass through the gateway.** Caddy sends the `/vault/` paths straight to the vault worker's own small listener (the hardened request handling of Secrets Service is kept for this). Vault tokens, secret values on reveal, and agent reads and writes travel between the caller and the vault worker only. The gateway never sees a vault token or a value, so taking over the gateway does not let an attacker replay them.
- **Each worker is the authority for its own grants.** Vault grants and vault tokens exist only in the vault's database. Passkey public keys are enrolled with each worker that verifies confirmations, through a ceremony the worker itself checks (see [02](02-identity-access.md#fresh-confirmation-for-sensitive-acts)). The gateway holds no copy it could alter.
- The gateway asks; the worker decides. A worker re-checks what it is asked to do against its own data. The gateway's word alone is never enough for a sensitive act.
- **Every operation a worker performs has a durable operation ID** written to the worker's own journal before it starts and when it ends. If the answer is lost, the gateway asks again with the same ID and gets the recorded outcome; it never causes a second execution. An operation whose outcome cannot be established is shown as "needs reconciliation" and waits for a person. The crash outcome of every hand-over (before journal, after journal, after effect, after answer) is specified and tested per worker.
- The internal protocol is small, versioned, length-limited JSON. One request, one answer, plus one stream type for chat. No pickled objects, no remote code.
- Every process can be stopped on its own. The interface then shows that module as unavailable, never as empty or healthy.
- A module can be switched off at install time. A small estate may run only the gateway and the collector.

### How LED is reached

The gateway binds to loopback only. Remote access goes through LED's own Caddy over a private network (Tailscale Serve first; others later), on one private HTTPS host name. This **bootstrap ingress** is part of the installer from the first phase: a fixed, minimal Caddy configuration with two destinations (the gateway and, once it exists, the vault listener). It does not depend on the Routes module. The management interface is never published through Funnel or a public route; the proxy worker refuses such a route. A fixed bootstrap route, not editable from the interface, keeps LED reachable when the route state is damaged. Loopback access always remains for recovery.

## Storage

**Chosen: SQLite, one database per process that needs one.** Write-ahead logging, strict file modes, one writer per database.

| Store | Owner | Holds |
|---|---|---|
| Gateway database | `led-gateway` | People, passkeys, sessions, tokens, scopes, agents, resources, observations, checks, incidents, reception items, threads, tasks, outbox, idempotency keys, audit |
| Vault database | `led-vault` | Folders, entries, vault grants, vault audit. The schema of Secrets Service version 3 is kept, so an existing vault can be adopted without re-encryption |
| Route state | `led-proxy` | Current and previous route state, the apply journal, Caddy's data |
| Time series | `led-gateway` | Numeric observations, rolled up: raw for 14 days, hourly for 90 days, daily for 2 years (all adjustable) |
| Concierge store | `led-gateway` | Conversations, notes, proposals, usage counts. The concierge process itself keeps no state |

Why not PostgreSQL from the start, as the Hub design proposed: LED must install on a clean machine by one person, back up as a few files, and run on a small box. A single-owner estate does not need a database server. Storage has schema migrations from the first commit and one data-access module per store. Nothing is prepared for another database (principle 12, [07](07-migration-roadmap.md#checked-against-build-once)): if several people or heavy agent traffic ever ask for PostgreSQL, that is a new decision with its own design. The transactional outbox, leases and idempotency keys from the Hub design work in SQLite.

SQLite limits are designed for, not hoped away: one writer per database with short transactions and a busy timeout; a full disk makes LED read-only and says so (it never drops observations silently, and the vault refuses writes rather than risk a torn one); retention is enforced by a nightly job with a size budget that the owner sees.

**Backup protocol.** `led backup` asks every store owner for a snapshot at one shared marker: each process finishes its open transaction, records the marker in its journal, and takes an online copy of its own store. The bundle holds the copies, a manifest with the marker, versions and digests, and is encrypted. The vault master key is never in the bundle; its own backup is separate and documented. `led restore` checks the manifest, restores all stores to the same marker, starts every worker paused, re-evaluates leases, approvals and operations that were in flight, and tells the owner which tokens to rotate. **Restore on a clean machine is a gate of phase 1, and again of every phase before it takes real data**, not something left for the beta.

**Audit checkpoints.** A hash chain alone cannot show that its tail was cut off or that it was rewritten whole. Each audit log therefore sends its current head (a digest and a count, nothing else) to an outside place on a schedule: the heartbeat receiver, an e-mail to the owner, or a second host. `led audit verify` checks the chain against the last checkpoints.

## Technology

| Layer | Choice | Reason |
|---|---|---|
| Language | Python 3.11 or later | Both working tools are Python; one language for the family |
| Gateway web layer | An ASGI stack (Starlette with uvicorn) | Streaming for chat and events, the official MCP SDK, tested request handling. The two hand-written servers are not carried over |
| MCP | The official Python MCP SDK, Streamable HTTP | Same choice as VibeSynergy's MCP server; tested against real clients before each release |
| Workers | Standard library plus `cryptography` | The parts that hold power keep the fewest dependencies |
| Passkeys | A maintained WebAuthn library | No hand-written cryptography |
| Interface | Server-rendered HTML, the MegaVibe design system, small plain JavaScript, no build step | The house standard; works on a phone and without JavaScript for reading |
| Live updates | Server-sent events | One direction is enough; simple to proxy |
| Packaging | One Python package `led`, systemd units, an installer command | Clean-machine install is the first gate |

Dependencies are pinned and scanned in CI. Public CI runs on hosted runners.

## Repository layout

```text
led/
  gateway/        web app: identity, policy, api, mcp, ui, events
  estate/         resources, observations, checks, incidents, time series
  reception/      needs-you items, approvals, notifications, briefing
  hub/            agents, threads, tasks, leases, outbox, delivery adapters
  concierge/      model loop, providers, tools, proposals (runs as its own process)
  vault/          worker: store (from Secrets Service), grants, broker
  proxy/          worker: model, runtime, edge, apply journal (from Laddy)
  collector/      worker: scheduler and built-in adapters
  operator/       worker: allow-listed system actions
  common/         internal protocol, storage layer, audit chain, i18n
  design/         vendored design-system release, with its version noted
docs/             design, operator guide, API reference, in English and Dutch
packaging/        systemd units, installer, backup and restore
examples/         synthetic demo estate
tests/            unit, permission, failure-state, browser and install tests
```

Each top-level module may import `common` and its own package only. Calls between modules go through the gateway's service layer or the internal protocol. A test fails the build when a module imports another module's internals, when a stylesheet uses a raw colour, or when a text is missing in one of the two languages.

## What LED needs to run

One Linux machine with systemd, Python 3.11 or later, 2 processor cores, 2 GB of memory and 5 GB of disk is the supported minimum, for an estate of up to about 500 resources, 50 agents and one observation per resource per minute. Larger estates are measured before they are promised. LED itself appears in its own Estate with its memory, disk and queue lengths.

## Install profiles

- **Demo**: a synthetic estate with made-up hosts, agents and incidents. Used for screenshots, tests and trying LED out.
- **Blank**: an empty estate and a first-run guide.
- **Private profile**: the owner's real configuration, kept outside the repository. The maintainer's own estate is one such profile and nothing in the code depends on it.

No telemetry. No outbound calls except those an adapter, a model provider connection, a notification channel, the heartbeat or an audit checkpoint was set up to make, all through `led-egress`.
