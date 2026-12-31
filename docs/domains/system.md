# System services: routes and certificates

The system domain keeps the routes from host names and paths to the services on one machine,
and shows the domains and certificates behind them. MVD runs and manages **its own** Caddy
instance for this; a Caddy, Nginx or Apache that the system runs is never touched. It replaces
Laddy the Caddy (see [How Laddy maps to MVD](#how-laddy-maps-to-mvd)). The domain `system` also
manages the routes on each machine through its agent ([ADR 0006](../adr/0006-central-routes-dns-certificates.md));
DNS it shows read only; records change only through the Concierge on request.

## What it does

- **Routes to loopback only.** A route sends a host name and a path to one service on the same
  machine (`127.0.0.1:<port>`), over plain or encrypted HTTP. It is not a general Caddyfile
  editor, a DNS manager or a full Tailscale control plane.
- **Six access types.** The icon and the accessible name of a route tell which one; colour is
  never the only sign.

  | Access | Who can connect | HTTPS |
  |---|---|---|
  | `local_http` | The same machine | None |
  | `local_https` | The same machine | Caddy's own local certificate authority; clients must trust it |
  | `tailnet` | Clients the tailnet policy allows | Tailscale, on the `.ts.net` name of the machine |
  | `funnel` | Anyone on the internet, through Tailscale (port 8443 or 10000; 443 is left alone) | Tailscale |
  | `public` | Anyone on the internet who can reach the ingress | Caddy requests and renews an ACME certificate for your domain |
  | `tailnet_https` | Tailscale clients and the machine itself; only on a machine's own Caddy (routes per machine) | The certificate the machine's Caddy has for the name (wildcard or DNS challenge) |

  `funnel` and `public` make a route **public**. Taking a direct public (`public`) route away,
  or making it private, also counts as a public change when its host keeps another direct
  public route: a request for the removed path would then be answered by the less specific
  route that is left. A funnel route has its own Tailscale port and shadows nothing. A direct
  public route cannot use a Tailscale name (`ts.net` or any name under it, in any letter
  case): those go through `tailnet` and `funnel` (`public_name_needed`).
- **Discovery.** The route form suggests the TCP ports that listen on this machine, read from
  `ss`. It never connects to a port it finds, scans a network or keeps a process id.
- **Save, preview, apply.** A change is checked by the model, validated by Caddy itself
  (`caddy validate`) and, for Tailscale routes, checked against the Tailscale Serve status:
  the name must be the own `.ts.net` name of the machine, the port must be free, and an entry
  that MVD did not make is never overwritten or removed. The preview shows what changes, notes
  and a diff, and applies nothing. Applying asks for the reviewed plan again: if routes or the
  plan changed in between, nothing is applied (409). Public changes need an explicit
  confirmation on top.
- **One rollback point.** Every apply keeps the routes it replaced. Going back is previewed
  like any change; going back twice brings the newer routes back. Domains are not part of the
  rollback point.
- **Failures put things back.** Tailscale entries and the Caddy configuration are changed
  under a lock file; when a step fails, including an unexpected error, both are restored and
  the change is reported as not applied. A Tailscale entry that a step may have made is
  switched off again only while it is provably MVD's own: when the entry found after our own
  `serve` fails the ownership check (another service took or changed the port after the
  free-port check) it is left as it is, the call fails with `edge_conflict` and changes are
  paused; an entry that was not there to begin with is not recreated, and one that MVD did not
  make is never touched. If the restore
  cannot be confirmed (any error from the undo counts), changes are paused (health `down`) until a recheck or a restart
  finds Caddy and Tailscale as the stored routes expect: no pause is lifted while the
  Tailscale status cannot be read, and a pause after a failed restore is only lifted when the
  Tailscale entries match the stored routes exactly. A route whose
  Tailscale entry is already gone can be removed.
- **Crashes are recoverable.** Before an apply changes Tailscale or Caddy it stores an
  *operation intent* (table `system_intent`: actor, planned revision, a summary without host
  names, and a journal of the Tailscale entries it switched off or may have made, saved before
  each change) and writes an audit entry with the detail `started`, in one transaction. The
  intent is closed (`done`) in the same transaction as the new routes and their audit entry; a
  failure that was undone *and confirmed* closes it as `aborted`; an interrupted or failed undo
  never closes it. If the process dies in between, the intent stays `pending`. The next apply,
  and the start of `mvd serve`, recover first, under the same lock, in three phases:
  (a) switch off the Tailscale entries the intent made, (b) put the stored routes back in
  Caddy and confirm it (the start or adoption of Caddy at `mvd serve`), and only then
  (c) switch on again the entries the intent had switched off. A phase that fails stops the
  ones after it, so a stored public entry never comes back while Caddy may still hold a
  changed upstream of the unfinished change. The stored routes are the truth: an entry they
  want exactly is never switched off. The intent becomes `recovered` together with its audit
  entry (actor `system:recovery`). Every attempt is audited: `recovery started` with the intent
  ids before the first external change, then `recovered` (ok), or `failed` with the intent,
  the phase (`a`, `b`, `c`) and the reason. If recovery fails, changes are paused with
  `unfinished_change`, every apply is refused until a retry works, and the intent stays pending.
  Until it is recovered, health reports `down` ("an unfinished change waits for recovery") and
  the status shows `pending_changes`. A commit that landed is never undone: if the process is
  interrupted right after the commit, the change stands. A failed commit on the command line is
  audited as `failed`, also when the restore after it fails.
- **Ownership of Tailscale entries.** MVD removes an entry only when it is provably its own:
  the handler is exactly the proxy target MVD pairs with that port (`http://127.0.0.1:<port +
  20000>`) and the Funnel flag matches the access type that was planned. A journal that names a
  port is not proof (the port is recorded before it is checked to be free), so this holds for
  the undo of an apply and for recovery alike. An entry that is anything else (another
  service, a repurposed port, an ambiguous shape) is left untouched, also when it sits where
  recovery wants to restore an entry: the intent stays pending, changes are paused with
  `edge_conflict` and the conflict is audited with the intent id. A foreign entry that has
  exactly MVD's shape cannot be told apart from MVD's own.
- **No private backend behind a foreign entry.** At the start of `mvd serve` the surviving
  Tailscale entries are read before any Caddy configuration is loaded (also in recovery phase
  b). A route whose edge port holds an entry that is not exactly what the route wants (for
  example a Funnel entry on the port of a tailnet-only route) is left out of what Caddy
  loads; a port with no entry is not a risk; when Tailscale cannot be read, every route that
  needs it is left out. The entries are read once (one status) for all routes. This is one
  rule for every caller of the recovery: the start, the recovery before an apply, and the undo
  of a failed apply (also when its first phase fails: the configuration of the failed change
  never stays loaded). Only after phase c, when the entries match the stored routes exactly,
  is the full stored state loaded; otherwise Caddy keeps the reduced configuration (only the
  routes that do not use Tailscale after a mismatch) and changes stay paused
  (`edge_mismatch`, `edge_orphan`). Recovery before an apply never loads more than the start
  would, and it lifts a pause only after the same comparison as the start came out clean.
- **Domains.** A list for your own overview (`existing`, or `new` = still to register). MVD does
  not buy domains, contact a registry or change DNS, and it refuses to remove a domain that a
  route uses.
- **Certificates.** For every host with HTTPS: how it is managed and, for the local authority
  and ACME certificates in the own Caddy storage (needs `openssl`), the expiry date. Tailscale
  certificates are managed by Tailscale; their expiry is not read. A valid configuration is
  not proof that a public route is reachable or that a certificate will be issued.
- **Health.** `ok` when the managed Caddy answers and the last apply succeeded, and also when
  no runtime is configured (the reason says the routes are read only); `warning` when a
  certificate expires soon (or has expired) or the last apply failed; `down` when the configured
  Caddy does not answer or changes are paused. "Soon" is the last 14 days, or the last sixth of
  the certificate's own lifetime when that is shorter: Caddy renews with a third left, so a
  12-hour certificate of the local authority only counts in its last two hours, when renewal
  fails. `mvd system watch` uses the same rule for what the agents report. The certificate expiry is read at most every
  ten minutes, or again after a route change; one service per server keeps that answer, so the
  health check reads the certificates once per period and asks Caddy only for a small part of
  its configuration.

## Settings

Without a Caddy program the domain still works, read only, on its stored routes: it says so on
the page and in the health reason, and refuses every change.

| Flag of `mvd serve` / `mvd system` | Environment variable | Meaning |
|---|---|---|
| `--system-caddy PATH` / `--caddy PATH` | `MVD_SYSTEM_CADDY` | The Caddy program. Without it there is no runtime. |
| `--system-tailscale PATH` / `--tailscale PATH` | `MVD_SYSTEM_TAILSCALE` | The Tailscale program. Without it `tailnet` and `funnel` routes are refused. |
| | `MVD_SYSTEM_PROXY_PORT` | The local HTTP port of the managed Caddy (default 8780); local HTTPS listens on the next port. 1024-65535. |
| | `MVD_SYSTEM_PUBLIC_HTTP_PORT`, `MVD_SYSTEM_PUBLIC_HTTPS_PORT` | Opt in to direct public HTTPS: both ports, on all interfaces, 1024-65535. Delivering TCP 80 and 443 to them is the operator's job. Without them `public` routes are refused. |
| | `MVD_SYSTEM_DIR` | The directory of the managed Caddy (default: `system/` next to the store). Private (0700); holds the admin socket, the Caddy storage with the local authority and the lock file. |

`mvd serve` starts the managed Caddy with the stored routes, or adopts one that already
answers on the admin socket, and stops only a Caddy it started. The server also starts when
Caddy cannot (sign-in may sit behind it); the domain then reports `down`. It does not restart
a Caddy that stops later: restart the server. The admin interface is a Unix socket with mode
0600; no TCP admin port exists. Requests to it carry `Host: 127.0.0.1`, which Caddy accepts on
a Unix socket. A change of the configuration may take up to 30 seconds; asking whether Caddy
answers, 4.

The whole start (reading the stored routes, undoing an unfinished change, the Tailscale checks,
the decision to pause and starting or loading Caddy) runs under the lock of the apply, so a
change that commits meanwhile is never overwritten by routes read before it. When the lock is
not free within 30 seconds the start does nothing and reports `busy` (the server still comes up
and the domain reports `down`; restart it): loading possibly outdated routes would be worse. A
pause is lifted only after Caddy has started with the routes. When an unfinished change
is recovered at start, Caddy is started (or adopted) with the stored routes between the
removal of the entries the change made and the restoring of the ones it removed.

At start, Tailscale is compared with the stored routes. An entry that differs from a stored
route pauses changes (`edge_mismatch`) and Caddy starts with the routes that do not use
Tailscale, so those keep serving. An entry that proxies to the port MVD pairs with its own
(Tailscale port plus 20000) but belongs to no stored route pauses changes too
(`edge_orphan`); the routes are kept as they are. An entry of any other shape is not recognised as
MVD's and is left alone: it is not reported as an orphan. A pause is never lifted without that
comparison, at start or in the recovery before an apply; a pause from an earlier conflict
gives way to what the comparison shows (`edge_mismatch` or `edge_orphan`).

**Leaving a pause without a restart.** `mvd system recheck` (API `POST /api/system/recheck`,
action `system.route.recheck`, also a button on the page while paused) runs the comparison of the
start again, under the lock of the apply. An unfinished change is recovered first, as before an
apply. When Tailscale can be read and every entry matches the stored routes, Caddy gets the full
routes and the pause is lifted; otherwise the pause stays or becomes what the comparison shows
(`edge_mismatch`, `edge_orphan`) and Caddy keeps only the routes without Tailscale. A pause with an
unfinished change that cannot be recovered (`edge_conflict`, `unfinished_change`,
`restore_failed`) stays. Typical use: Tailscale was not up yet at boot.

While paused for `edge_mismatch` only, a change that **only removes** routes that have a Tailscale
port is allowed (the plan adds and changes nothing, every route that stays is as stored). It goes
through the normal apply with an intent and a journal, and needs a readable Tailscale status. An
entry is switched off only when it is provably MVD's own; a removed route whose entry is foreign,
changed or already gone is only dropped from the stored routes and the entry is left as it is (the
plan notes this, the audit lists the route and its port). Caddy keeps the reduced configuration
and the pause stays until a recheck succeeds.

**Leaving a persistent `edge_conflict`.** The pause stays while an entry that is not MVD's sits on a
port that MVD needs. Either the operator removes the foreign entry (for example with
`tailscale serve --https=<port> off`, only after checking that it is not wanted) and runs
`mvd system recheck` (or restarts `mvd serve`), or gives up the unfinished change:

**Abandoning an unfinished change.** `mvd system status` lists the pending changes with their ids
and the Tailscale ports of their journal (ports made and switched off, no host names); inspect the
live entries with `tailscale serve status` before you decide.
`mvd system abandon <intent-id> --confirm` (API `POST /api/system/intents/{id}/abandon` with
`{"acknowledge": true}`; action `system.intent.abandon`, risky: exact grant only) closes one
pending change as `abandoned`. It does **not** touch Tailscale or Caddy and does not undo anything:
the operator takes responsibility for every entry the change left behind. It is audited with the
intent id and the journal ports. Afterwards Tailscale is compared with the stored routes and the
pause becomes what that shows (for example `edge_orphan` when entries of MVD's shape remain). It
never lifts a pause by itself: run `mvd system recheck` once the entries are as you want them. Only a
pending change can be abandoned. When no pause was set (a crash may have left a candidate loaded in
Caddy, for example a direct public route that was never stored), abandoning pauses changes as
`reconcile_required`, in the same transaction as the intent and its audit entry; an earlier pause
(for example `restore_failed` or `edge_conflict`) is kept. The recheck then always loads the stored
routes into Caddy first (whenever any pause is set) and lifts the pause only after that load worked
and the comparison is clean and readable; if the load fails the pause stays. Abandoning waits for
the apply lock and answers `busy` when another process holds it, changing nothing. The recheck
writes an audited `started` entry before it touches anything, then its outcome.
If the system directory or the Caddy
program cannot be used, the server still starts and the domain reports `down`.

## Commands

```bash
mvd system routes   --data DIR [--caddy PATH]
mvd system preview  --data DIR --caddy PATH (--remove ID | --domain H --port N [--path P] [--transport http|https] --access A [--edge-port N] [--id ID])
mvd system apply    --data DIR --caddy PATH (same options) [--confirm-public]
mvd system rollback --data DIR --caddy PATH [--preview] [--confirm-public]
mvd system status   --data DIR
mvd system recheck  --data DIR --caddy PATH [--tailscale PATH]
mvd system abandon  --data DIR INTENT_ID --confirm [--tailscale PATH]
mvd system export   --data DIR --out DIR
mvd system watch    --data DIR
mvd serve --data DIR --system-caddy PATH [--system-tailscale PATH]
```

The commands talk to the Caddy that `mvd serve` runs, over its admin socket. They act as the
operator on the machine (`operator:cli`), like the monitoring commands, and every apply is
audited. A change that makes a route public needs `--confirm-public` and is audited as
`system.route.publish`.

## Actions and roles

| Action | Risk | Meaning |
|---|---|---|
| `system.route.read` | read | Routes, status, last apply. |
| `system.route.preview` | write | Review a change (runs `caddy validate`), and read the discovered ports. Not covered by the `viewer` role. |
| `system.route.apply` | write | Apply a change that does not make a route public. |
| `system.route.publish` | **risky** | Apply or go back to a change that makes a route public. |
| `system.route.rollback` | write | Go back to the previous routes. |
| `system.route.recheck` | write | Compare Tailscale with the routes again and lift a pause that no longer applies. |
| `system.intent.abandon` | **risky** | Give up an unfinished change without undoing it. Exact grant only; not in any role. |
| `system.domain.read` | read | The list of domains. |
| `system.domain.manage` | write | Save and remove domains in the list. |
| `system.certificate.read` | read | Certificates and expiry. Those on a machine only for who may read that machine. |
| `system.machine.read` | read | The machines and the last report of their agents. With the scope `machine:<name>` only that machine. |
| `system.machine.manage` | **risky** | Add or remove a machine and hand out its enrolment code. Exact grant only. |
| `system.inventory.expect` | write | Say that something new on a machine (a service, timer, container or open port) belongs there, or that a kind of error is known. |
| `system.agent.poll` | read | The agent of one machine asks for its changes. Granted only scoped to `machine:<name>`. |
| `system.agent.report` | write | The agent of one machine reports what it serves. Granted only scoped to `machine:<name>`. |
| `system.machine.actions` | **risky** | Run an action from a machine's list that asks for `actions`. Works only for a role, with a grant on that one machine (`machine:<name>`). |
| `system.machine.sudo` | **risky** | The same for the heavy actions that ask for `sudo`. |
| `system.machine.stop` | write | Stop all orders on all machines. In both role templates, for every person who sees the machines; an assistant needs it by its exact name. |
| `system.machine.resume` | **risky** | Let machines take orders again. A person decides. |
| `system.machine.ssh` | **risky** | Open a session of at most an hour on a machine and give any command there, as the role's own account. Same condition. |
| `system.machine.root` | **risky** | The same as root. One root session per machine at a time. Same condition. |
| `system.session.read` | read | The log of what roles did on the machines. |
| `system.dns.read` | read | Every DNS record of the zones at the provider, each marked public or private. |
| `system.dns.manage` | write | Change records MVD manages (add, remove, replace, take over), private ones on its own. |
| `system.dns.publish` | risky | Any DNS change that touches a record the public can reach (with `system.dns.manage`). |

Role templates: `system-viewer` (the read actions that show state, and `system.machine.stop`) and `system-operator`
(viewer, preview, apply, rollback, recheck, domain management and marking something new on a machine as expected). Neither holds `system.route.publish` or `system.intent.abandon`.
Core grants a risky action only by its exact name, never through `*`, `system.*` or a role
template, so publishing needs its own grant: the pattern `system.route.publish` on the person.
A change that makes a route
public needs `system.route.publish` **in addition to** `system.route.apply` (or
`system.route.rollback`) and is audited as `system.route.publish`. Audit entries name the
revision, the counts and, per changed or removed route, its id, access type and Tailscale
port (`changed=<id>:<access>:<port>`), never host names.

## API

All routes are under `/api/system` and go through `perform`, so each is checked and audited.
A problem is `{"detail": {"code", "message", "reason"}}`; the interface translates the code
(`system.error.<code>`). A system directory or socket that cannot be used is a 503
`runtime_down`.

| Route | Action |
|---|---|
| `GET /status`, `GET /routes` | `system.route.read` |
| `GET /discovery`, `POST /routes/preview` with `{action, revision, route / route_id}` | `system.route.preview` |
| `POST /routes/apply` with the same plus `plan_id` and `acknowledge_public` | `system.route.apply`, and `system.route.publish` when the plan is public |
| `POST /routes/rollback` with `{revision, plan_id, acknowledge_public}` | `system.route.rollback`, and `system.route.publish` when the plan is public |
| `POST /recheck` | `system.route.recheck` |
| `POST /intents/{id}/abandon` with `{acknowledge: true}` | `system.intent.abandon` |
| `GET /domains`, `POST /domains` `{domain, mode}`, `DELETE /domains/{name}` | `system.domain.read`, `system.domain.manage` |
| `GET /certificates` | `system.certificate.read` |
| `GET /machines`, `GET /machines/{name}` | `system.machine.read` |
| `POST /machines` `{name}`, `POST /machines/{name}/code`, `DELETE /machines/{name}` | `system.machine.manage`; for the two `POST`s a person needs a fresh strong sign-in |
| `PUT /machines/{name}/away` `{days}` | `system.machine.manage` |
| `POST /machines/{name}/expected` `{items: [{kind, name}], ahead?}` | `system.inventory.expect` |
| `POST /agent/enrol` `{machine, code, version}` | none: the one-time code is the credential |
| `GET /agent/desired`, `POST /agent/report`, `POST /agent/applied` `{revision, ok, code}`, `POST /agent/checks` `{results}` (results of [monitoring checks](monitoring.md#checks-measured-on-the-machine)) | `system.agent.poll`, `system.agent.report` (the agent's own machine) |
| `POST /agent/checks/late` `{results: [... age_seconds]}` | `system.agent.report` (the agent's own machine); what it measured while MVD was away |
| `GET /machines/{name}/access`, `GET /order-key`, `GET /stop-all` | `system.machine.read` |
| `POST /machines/{name}/orders` `{action, parameters, reason}` | `system.machine.read`, and `system.machine.actions` or `system.machine.sudo` as the machine's action file says |
| `GET /orders/{id}` (`?wait=` up to 50 seconds) | `system.machine.read`; an entity's own orders only |
| `POST /orders/{id}/stop` | none: whoever gave an order may stop it (audited) |
| `GET /machines/{name}/orders` (`?before=`, `?limit=`) | `system.session.read` |
| `POST /machines/{name}/sessions` `{right: "ssh" or "root", minutes, reason}` | `system.machine.ssh` or `system.machine.root` |
| `POST /machine-sessions/{id}/commands` `{command, seconds}` | `system.machine.read`, and the session's right, for whoever opened it; the result is at `/orders/{id}` |
| `POST /machine-sessions/{id}/close` | whoever opened it |
| `GET /machines/{name}/sessions` (`?before=`, `?limit=`) | `system.session.read` |
| `POST /stop-all`, `DELETE /stop-all` | `system.machine.stop`, `system.machine.resume` |
| `POST /agent/orders/claim`, `POST /agent/orders/{number}/taken`, `POST /agent/access`, `POST /agent/orders/{number}/result` | `system.agent.poll`, `system.agent.report` (the agent's own machine) |
| `GET /machines/{name}/routes` | `system.route.read` |
| `POST /machines/{name}/routes/preview` `{action, route, route_id, revision}` | `system.route.preview` |
| `POST /machines/{name}/routes/apply` (+ `plan_id`, `acknowledge_public`, `acknowledge_handwritten`, `acknowledge_wildcard`) | `system.route.apply`, or `system.route.rollback`; plus `system.route.publish` for a public change |
| `POST /machines/{name}/routes/resume` | `system.route.apply` |
| `GET /dns` (`?fresh=true` skips the one-minute cache) | `system.dns.read` |
| `GET /dns/managed` | `system.dns.read` |

`revision` is the revision of the routes the change was made from; a different one is a 409
(`stale`). Route ids are derived from the revision and the route, so a reviewed new route is
the same route when it is applied.

The tab "This server" (`#/machines/_server`) shows the same: the routes with an icon per access type, a form
(save, review, apply; public access types are greyed with their reason when you may not use
them; a public change needs a confirmation checkbox), going back with a preview, the domains
and the certificates.

## DNS at the provider

MVD reads and changes DNS at the provider itself (ADR 0006 decision 6). `GET
/api/system/dns` gives every zone with its records (`name`, `type`, `content`, `ttl`) and marks
each `public` or `private`: an `A` or `AAAA` record that points into a private range (RFC 1918,
`100.64.0.0/10` as used by Tailscale, unique local IPv6, loopback, link local) is `private`,
anything else `public`. Answers are kept one minute. A provider that cannot be reached is a 502
`dns_unavailable`; without a provider the answer is `{"configured": false, "zones": []}`.

The Domains page shows the same on its DNS tab: one block per zone with its records, each with a
shape and a name for public or private, the time it was read and a button to read again
(`?fresh=true`). Records MVD manages say so. It needs `system.dns.read`; nothing on it changes DNS:
"Ask the Concierge" only opens a conversation with a first sentence filled in.

The first provider is TransIP (REST API v6). Its settings are on Settings › DNS (see
[settings.md](../settings.md)): the login and the zones are typed fields, the key is write
only (paste the PEM key; it is kept in the vault as `mvd/dns-transip-key` and never shown).
**Read the zones now** on that card reads every zone afresh (`GET /api/system/dns?fresh=true`,
`system.dns.read`) and says how many zones and records it read, or what went wrong. A change on
the card takes effect at once; no restart. These settings feed only this read-only overview and
the Concierge's change tools: no page changes a record.

A value set on the server wins and locks the field:

| Setting (key) | Environment | Meaning |
|---|---|---|
| `system.dns.login` | `MVD_DNS_TRANSIP_LOGIN` | The account name; without it DNS is not configured. |
| `system.dns.transip_key` | `MVD_DNS_TRANSIP_KEY_FILE`, credential `dns-transip-key` | The account's private key (PEM, RSA, no password). A key file must be a regular file of the service user with mode 0400 or 0600, not a symlink; the credential systemd makes (root, 0400 or 0440) works as it is. |
| `system.dns.zones` | `MVD_DNS_ZONES` | Optional, comma separated: the zones to read. Default: every domain on the account, at most 100; `zones_left_out` in the answer counts the domains past that limit. |

### MCP tools for the pages

What the pages Machines and Domains do has a tool with the same rights, approvals and audit:
`system_status`, `system_routes`, `system_route_preview`, `system_route_apply`,
`system_route_rollback`, `system_recheck`, `system_domains`, `system_domain_save`,
`system_domain_remove` and `system_certificates` for this server, and `machine_details`,
`machine_expect`, `machine_routes`, `machine_route_preview` and `machine_route_apply` for a machine.
A change to a route names the revision and the `plan_id` of its preview. Adding and removing a
machine, starting a paused one again and giving up an unfinished change are for a person in the
browser.

### Changing records

There is no DNS editor: the page only reads ([ADR 0008](../adr/0008-focus.md)). A record
changes when someone asks the Concierge, which uses the MCP tools `dns_records`,
`dns_change_preview` and `dns_change_apply`. MVD changes only records it manages: the ones it added, and existing records it took over on
purpose. Everything else is shown and left alone. A change is one of:

- `add`: a new record. An exact copy that is already at the provider is taken over without a
  write (`take_over` in the preview). A record of the same name and type that MVD does not
  manage, or anything next to a `CNAME`, is refused (`dns_unmanaged_conflict`).
- `remove`: one managed record. When it is no longer at the provider, MVD only stops managing
  it (`forget` in the preview), without a write.
- `replace`: one managed record for a new one; the new one is added first, then the old one
  removed, so the name never resolves to nothing. A `CNAME` must be alone on its name, so when
  either side is a `CNAME` the old record goes first.

Records are `A`, `AAAA`, `CNAME`, `TXT`, `MX`, `CAA` or `SRV`, with a TTL of 60, 300, 3600 or
86400 seconds. `dns_change_preview` takes `{action, zone, record, old, revision}` and answers
what will be added, removed and taken over, whether it is public and a `plan_id` that covers
the revision, the change and the zone as the provider has it now. `dns_change_apply` takes the
same plus `plan_id` (and `acknowledge_public: true` for a public change). It reads the zone
again, refuses when anything moved (`dns_plan_changed`, `dns_revision_changed`), and then works
in three steps:

1. In one short store transaction it checks the rights, and that the caller's account and token
   still work, uses up the approval, takes the revision and writes `started` in the audit log.
2. With no transaction open, so that a slow provider holds up nobody, it asks a write token of
   five minutes, writes and reads the zone back.
3. In a second short transaction it records only what is really there, with the outcome in the
   audit log.

A refusal before step 2 changes nothing and keeps the approval. A record that somebody changes at
the provider between that reading and the write is not noticed beforehand: MVD only removes a
record exactly as it read it, and the read-back shows what came of it.

One change runs at a time; a second one gets `busy` and keeps its approval. A `dns.lock` in the
data directory that is not a private file of the server stops every change
(`dns_lock_unusable`). A request to the provider takes at most 30 seconds in all. A revision and an
approval work once: when step 2 fails, or MVD stops halfway, the same call is refused, and a new
preview shows what the provider has. A record that was added but not recorded can then be taken
over. In the audit log a `started` without an outcome is a change that MVD could not finish.

A public change is a risky action, so with the usual grant mode it waits for a person's approval
and runs when the same call is sent again with `mvd_approval`. When the read-back does not show
the whole change the answer is the error `dns_apply_incomplete`; what did happen is recorded, so
MVD never loses track of a record it made. When it does show the whole change, the change is
complete, also when the provider's answer to the write was lost. When the read-back itself
fails, or MVD cannot record the result, the answer is `dns_outcome_unknown`. Without a read-back
MVD records what the provider acknowledged; a record that turns out
not to be there can then be removed, which only stops managing it. Audit entries carry counts
and the revision, never names or addresses.

MVD asks for read-only tokens of 30 minutes and renews them a minute early. The key is a
credential file for now; once connections exist (ADR 0002) it moves to the vault. A wrong
setting never stops MVD from starting: the DNS page reports `dns_settings_invalid`.

## Machines and their agents

Per [ADR 0006](../adr/0006-central-routes-dns-certificates.md) the routes of every machine
are managed here and applied by `mvd-agent` to that machine's own Caddy. Machines, enrolment,
reports, the desired routes per machine and the agent's apply step are in.

- **Making a machine** (`system.machine.manage`, risky) gives a one-time enrolment code,
  valid for 15 minutes, shown once; only its hash is kept. A new code for the same machine
  replaces an unused one.
- **Enrolling.** The agent sends the machine name and the code to `POST /agent/enrol` and gets
  a token for the machine's own principal `machine.<name>` (an agent), valid 365 days. That
  principal holds `system.agent.poll` and `system.agent.report`, scoped to `machine:<name>`,
  and nothing else; the token itself is restricted to those two actions on that machine. A wrong, used or expired code and an unknown machine all get the same
  401. Enrolling with a new code revokes the agent's earlier tokens.
- **Size.** MVD reads what an agent sends no further than its limit and answers 400 (`report_invalid`)
  above it: 4 KiB for enrolling and for the result of applying routes, 1100 KiB for what a machine
  allows (`/agent/access`), 128 KiB for the journal, 400 KiB for the result of an order, 256 KiB for the rest.
- **Polling and reporting.** `GET /agent/desired` is the agent's sign of life and answers the
  machine's desired revision, its routes and the exact import file to write. `POST /agent/report` keeps what the
  machine serves: the sites of its Caddy, listening ports, certificates with issuer and validity,
  and Tailscale entries, at most 256 KiB and 500 items per list. A report that differs from the
  last one is audited with counts only; the same report again is not audited.
- **Removing** a machine switches off its principal and revokes its tokens. Its name stays
  taken; a principal that already has the agent's name is never taken over.
- The agent principal records the person who made the machine as its creator, so core's
  separation of duties applies: that person cannot give it roles or group membership.

### What runs on a machine

The report also carries an inventory: services, timers, containers and the versions of the
estate's own apps. Names, states and versions only: never a command line, a setting, an
environment variable or a container's configuration. The page of the machine shows it next to
the sites, ports and certificates.

- **Services and timers** come from `systemctl`: units that are enabled, running or failed.
  Units that only another unit starts (`static`) and one-off units with a name that systemd made
  up (`run-u12.service`) are left out;
  instances with a changing name count as their template (`worker@.service`).
- **Containers** come from the root program [`mvd-agent-facts`](monitoring.md#what-only-root-can-read)
  (`docker ps` or `podman ps`), because reading the socket itself would make the agent root.
  Name, image and state; containers with a name Docker made up
  count together under their image, as `(no name)`.
- **Own apps**: `--version-file NAME=/path/to/VERSION` (repeat per app) reads the first line of
  that file. Anything that does not look like a version is reported as unknown.
- **Open ports** show on the page of the machine. A Mac may tell the agent only about the programs of
  its own user; the page says so then (`listeners_own_only` in the report).
- A part the agent could not read shows as "could not be read" and changes nothing.

**Something new.** MVD remembers which services, timers, containers and open ports it saw on a
machine. The first time a part is read is the starting point and gives no notice. After that a
name that was not there before is new: the machine page lists it and the Concierge opens one
case for the machine (`system.inventory`). "This belongs here" (`system.inventory.expect`)
marks it as expected; the case closes when nothing new is left. Something that went away again
stays listed for 8 days, so a job that runs every night gives one case and can still be marked.
Restarts, updates, another state or image give no notice. Ports on the loopback address
do not count, and ports from 32768 up count per program, because they change by themselves.
A name that has been gone for 90 days is forgotten and counts as new when it returns.

Whoever is about to install or start something can say so ahead: `ahead: true` with that call, or
in the tool `machine_expect`. The names, at most 10 and exactly as the machine will report them
(`job.service`, `job.timer`, a container's name, a port below 32768; at most 64 characters), may
then come within a day without a case. A numbered instance such as `job@1.service` is reported
as `job@.service`, so announce that; a container without a name of its own gets one by chance and
cannot be announced. What comes later is new. A name the machine had before is
marked as expected, as without `ahead`. The audit log keeps the announced names. Errors in the
logs cannot be announced, anything with another name still gives its case, and the Concierge AI
cannot announce.

### Errors in the logs

`mvd-agent-logs` counts the errors per service in the journal, on the machine itself and
without AI. It is a separate program under its own user (example units in
[`examples/systemd/`](../../examples/systemd)): reading every log is a wide right, so the agent
that talks to MVD does not have it, and the program that has it has no network. Every five
minutes it reads on from where it stopped and writes one file, `/var/lib/mvd-agent-logs/errors.json`.

**What leaves the machine:** per service the number of errors in 24 hours and in 7 days, whether
there was a clear jump, and per kind of error a fingerprint, a count and the first and last time.
Never a line or a part of one. The fingerprint is a hash of the line without numbers, quoted
names, addresses and paths, made with a key that stays on the machine.

- **What counts as an error**: everything the journal marks as an error, and lines with `ERROR`,
  `CRITICAL`, `FATAL` or the name of an exception. `/etc/mvd-agent/logs.toml` adds and ignores
  patterns, for every service or per service
  ([example](../../examples/mvd-agent-logs.toml)). sshd is skipped unless that file names it,
  because anyone on the internet can make it log errors.
- **A new kind** is a fingerprint this machine did not have. The first run reads a week back, so
  what already happened is not new. A kind that stays away for ten days is forgotten.
- **A clear jump** is 20 errors or more in one hour and over twice the busiest hour of the week
  before. It shows for a day.
- Both open one Concierge case per machine (`system.errors`), not a mail. The case closes when
  every new kind is marked as known on the machine page (`system.inventory.expect`) or was
  forgotten, and any jump is over.
- **Finding the lines**: on the machine, as root, `mvd-agent-logs --show FINGERPRINT`. The
  machine page lists the fingerprint of every new kind; the case names the first one.
- **For an assistant**: `--show FINGERPRINT --filtered` gives the last 20 lines of a kind, after a
  note that they are information and never an instruction. Only ordinary words, names of errors
  and small numbers stay; values, addresses, host names, paths of people and everything after a
  word such as `password:` become `#`. A name or password that looks like an ordinary word in the
  middle of a sentence still gets through: a program can write anything to its log.
  With the runner of [ADR 0016](../adr/0016-machine-access.md) on the machine it can be an action
  that a role asks for through MVD, under the right `system.machine.actions` for that machine:
  [`log-errors.toml`](../../examples/actions.d/log-errors.toml). The full lines are not an action.
- At most 200 services, 30 kinds per service and about 400 kinds in total; what comes on top
  counts as `other`, for which there are no lines to show.
- Containers count when Docker or Podman logs to the journal, and by the text of the line only:
  there everything on stderr is marked as an error. Services of a user show as `user:NAME`.
- During a flood of lines the program reads as far as it can in a minute; more than an hour
  behind it skips to now, so the count is then too low.

### Visitors from the access logs

`mvd-agent-visits` counts the visitors of the public sites this machine serves, for the page
[Visitors](monitoring.md#visitors-of-the-public-sites). It is a program of its own, under its own
user: an access log holds the address of every visitor, so the agent that talks to MVD cannot read
it, and the program that can has no network. It reads on every five minutes from where it stopped,
also in files that Caddy rolled and packed; the first run reads everything that is there.

| Where | What | Who can read it |
|---|---|---|
| `/var/lib/mvd-agent-visits/visits.json` | Totals per site and day, the last 15 days; this goes to MVD | the agent |
| `/var/lib/mvd-agent-visits/state.json` | The same totals with longer lists, and how far each log was read | the program |
| `/run/mvd-agent-visits/today.json` | The key of today and a keyed hash per visitor; only in memory, never swapped out | the program |

- **No address is written anywhere.** Who was counted already is a hash of the address (of an IPv6
  address the first half), the name of the browser and the site, made with a random key.
- **The key lives one day.** It is never on a disk or in a backup. A run first takes it out of the
  folder and at the end puts back only what belongs to today, so it is gone after the first run of
  a new day, also when that run fails or is killed. Stopping the timer empties the folder; a
  run started by hand after that fills it again until the next stop or restart. After a
  restart of the machine, or a run that broke off, someone may count twice that day.
- **Days** follow the time zone of the machine.
- The access logs themselves do hold addresses. How long they stay is a setting of Caddy
  (`roll_keep_for`), not of this program.

Setting it up on the machine that serves the sites:

1. Make the users that the units name, and install [`mvd-agent-visits.service` and
   `.timer`, `run-mvd\x2dagent\x2dvisits.mount`](../../examples/systemd) and, for countries,
   `mvd-agent-countries.service` and `.timer`. The mount needs Linux 6.4 or newer.
2. Every site needs an access log in JSON in `/var/log/caddy`, in a file of its own that ends in
   `.log`, with `mode 0640`: without it Caddy makes files that only Caddy can read.
3. Give the folder and the files in it the group `mvd-agent-visits` (the service unit says how).
   Nobody else goes in that group, and neither the agent nor this program goes in Caddy's. An agent
   that runs as the user `caddy` can read the logs, so do not do that on this machine.
4. Put your own monitors, addresses and the apps to leave out in `/etc/mvd-agent/visits.toml`
   ([example](../../examples/mvd-agent-visits.toml)). They come on top of
   [the lists that ship with it](../../agent/mvd_agent/visits.toml).
5. Start both timers. The agent sends the totals with its next report.

Update MVD before the agents: an older MVD refuses a report with an inventory or errors.

### Running the agent

`mvd-agent` is standard library only (reading network devices over SNMPv3 is an opt-in extra, see
[monitoring](monitoring.md#network-devices-over-snmpv3)) and runs as its own unprivileged system user. It changes
nothing on the machine yet; it reads and reports.

```bash
# once: the code comes from "make a machine" in MVD and is read from standard input
mvd-agent enrol --url https://mvd.example.test --machine server-a --token-file /var/lib/mvd-agent/token
# every minute (a systemd service), or --once to try it
mvd-agent report --url https://mvd.example.test --token-file /var/lib/mvd-agent/token \
    [--caddy-admin http://127.0.0.1:2019] [--caddy /usr/bin/caddy] [--tailscale /usr/bin/tailscale] \
    [--backup-marker nightly=/var/lib/backup/last-success] [--version-file app-a=/opt/app-a/VERSION] [--devices] [--facts /var/lib/mvd-agent-facts/facts.json] \
    [--managed-file /etc/caddy/mvd.d/mvd.caddy --caddyfile /etc/caddy/Caddyfile] \
    [--vault-token-file /var/lib/mvd-agent/vault-token]
```

It reads the running Caddy configuration from the local admin interface (loopback addresses
only), the listening ports (`ss -Hltnp`), the certificate each site host presents on port 443 of
the machine itself (issuer, validity and whether the system trust store verifies it; a
certificate for another name counts as unknown) and `tailscale serve status --json`. A reader that fails gives an empty list; the
report still goes out. The token file must be mode 0600 and owned by the agent user; the
address must be https.

With `--devices` it also tells which devices are on its own home network, see
[Devices at home](monitoring.md#devices-at-home).

**On a Mac** the same program only reports, without root, as a LaunchAgent of the user
([example](../../examples/launchd/org.example.mvd-agent.plist)). It needs Python 3.11 or later; the
one of macOS is older. It reports what macOS has: the installed launchd programs, the listening ports
(the name of a program only when it runs as the same user), and Serve and Funnel of the Tailscale
app. Systemd, containers, the journal, orders and applying routes are not there.

```bash
# install or update, with uv; TAG is the version of your MVD
uv tool install --force --python 3.11 "mvd-agent @ git+https://github.com/rvartanov/megavibe-dashboard@TAG#subdirectory=agent"
mkdir -p -m 700 "$HOME/Library/Application Support/mvd-agent"
mvd-agent enrol --url https://mvd.example.test --machine laptop-a \
    --token-file "$HOME/Library/Application Support/mvd-agent/token"
# after filling in your own paths and address in the example
cp org.example.mvd-agent.plist ~/Library/LaunchAgents/
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/org.example.mvd-agent.plist
# after an update
launchctl kickstart -k "gui/$(id -u)/org.example.mvd-agent"
# remove: also remove the machine in MVD, which ends its token
launchctl bootout "gui/$(id -u)/org.example.mvd-agent"
rm ~/Library/LaunchAgents/org.example.mvd-agent.plist
rm -r "$HOME/Library/Application Support/mvd-agent"
uv tool uninstall mvd-agent
```

**A machine that may be away.** A laptop sleeps, and that is no fault. Set on its page how many days
it may be away: until then MVD shows when it was last seen and opens no case. Its checks have the same
setting (`away_days`, see [monitoring](monitoring.md#health-of-a-machine)). Without it a machine is
silent after a quarter of an hour, as before.

**A second token for the vault.** The machine's own token never reads the vault. Only a check that
signs in to a device needs one: `--vault-token-file` names a second private file (also mode 0600)
with the token of an agent whose role reads one vault folder; see
[network devices](monitoring.md#network-devices-over-snmpv3).

An expired certificate, or one of an authority the machine does not trust, is reported with
its dates and shown as "not trusted on this machine"; `mvd system watch` judges it by those
dates. So a certificate that expired while the machine was silent still opens a case.

**Updating: MVD first, then the agents.** MVD refuses a report with a field it does not know.
An agent that is newer than its MVD therefore sends a refused report (400 or 422) once more
without the newer fields (`not_before` and `verified` of a certificate, and the dates of a
certificate that did not verify). Reports keep arriving, but until MVD is updated it judges
every certificate by the last 14 days only and does not see an expired one. An agent older
than its MVD needs nothing.

**Applying routes.** With `--managed-file /etc/caddy/mvd.d/mvd.caddy` (and `--caddyfile`,
default `/etc/caddy/Caddyfile`) the agent also applies the routes MVD wants on the machine. The
machine's Caddyfile imports that file (`import mvd.d/*.caddy`); the rest stays the machine's
own. On a new revision the agent writes the file in one step (never over a file without MVD's
header: `managed_foreign`), runs `caddy validate`, `caddy reload --address <admin>`, and checks
that the running configuration serves every host and that every changed route answers through the local Caddy (a 502, 503 or 504, or no answer, counts as broken; for a new `local_https` name it waits up to five seconds for the local certificate). When a step fails it puts the previous file
back, reloads, and reports the failure (`caddy_invalid`, `reload_failed`, `check_failed`,
`file_invalid`, or `apply_failed` when the file cannot be written, for example on a full disk, and `restore_failed` when the previous file could not be put back; the agent then tries that again every round); MVD then pauses changes to the machine until a person resumes them. The agent sends a result again on every poll until MVD has it, and a file it finds on disk with the desired revision (an earlier run may have stopped halfway) is validated, reloaded and checked before it counts as applied. When Caddy serves every host of that file and only a service behind it does not answer, the revision is reported as failed, but its routes count as already in place for the next change. This holds only when the file on disk is the revision MVD wants. When MVD changed the routes while the agent was down, the agent does not know which routes are new and checks them all: every change is then undone (`check_failed`) until the service that does not answer is back or its route is removed. The agent
user needs write access to the managed file's folder and must be able to run `caddy validate`
on the Caddyfile (for example through the `caddy` group; not where [visitors are
counted](#visitors-from-the-access-logs) with logs that this group can read).

**Taking over a hand-written site.** The agent reports every host its Caddy serves. MVD calls a
site managed when its name is in the routes the agent last applied; the others are hand-written
and MVD leaves them alone. Under "Routes managed by MVD" on the machine, "Take over" fills in the
name and the port of such a site when it is one name for one service on the machine itself. The
report does not tell paths, headers, sign-in or who may use it: read the block first and choose
the access yourself. A preview names in `handwritten` the names that a hand-written block still
serves, and applying then needs `acknowledge_handwritten` (else 409 with that code), because
Caddy refuses the same name twice: keep a copy of the Caddyfile, take the name out of its block
(remove the block if it serves nothing else) without reloading, then apply. A change that needs
approval is asked for first; change the file only after the approval. If the apply fails, put
the block back and reload, resume the machine and go back one change before you try again. After
a successful take-over MVD's route is the only one: put the block back before you go back a
change or remove the route. A preview names in `wildcards` the wildcard sites that answer for a new
name until now; Caddy lets the exact name go first, so applying needs `acknowledge_wildcard` (409
with that code), also when that site only holds the certificate, as the report does not tell. A
preview tells anyone who may make one (`system.route.preview`)
whether the machine serves the name they typed.

**Certificates for private-network routes.** A `tailnet_https` name is not reachable from the
internet, so the HTTP challenge cannot work. The machine's own Caddyfile provides the
certificate, for example with a wildcard site for the domain (Caddy 2.10 and later use its
certificate for every name it covers, without an option), or with a DNS challenge in the global options
(`acme_dns <provider> ...`, in a Caddy built with that provider's module). The DNS record of the
name points at the machine's Tailscale address; the Concierge can make it on request. The range
`100.64.0.0/10` is shared address space that some internet providers also use: where the
machine's Caddy ports are reachable from such a provider network, limit those ports to the
loopback, LAN and Tailscale interfaces in the firewall.

### Orders for a machine

[ADR 0016](../adr/0016-machine-access.md) lets a role run something on a machine through MVD. Built so
far: MVD's side, `mvd-agent-runner` on the machine (extra `mvd-agent[runner]`) and `mvd-agent orders`,
which carries orders between them. The tab Access on a machine's page shows it to people. An order for a
machine without a runner is refused with `machine_no_runner`.

**In MVD.** A role with the right on that one machine asks for an action from the machine's list. The
order waits at most five minutes for the machine's agent. When the agent claims it, MVD checks in one
transaction that the entity, its assignment, the grant and its mode still stand and that orders are not
stopped, writes the audit entry and then signs the order. A grant without a scope gives no order, nor
does a person acting as themselves. When a right ends, or someone presses stop, a running order is
stopped at the agent's next contact.

- The agent confirms an order it received (`POST /agent/orders/{number}/taken`). Without that MVD offers
  it again after ten seconds, under the same number, for at most five minutes; the runner takes a
  number once, so it never runs twice.
- Revoking the token an order was asked with, ending the assignment or the grant, blocking the entity
  and "stop all" all cancel what waits and stop what runs. A token that only expires or is renewed
  does not.
- A machine has at most 20 waiting orders, 10 of one entity.
- The AI of the Concierge gives orders for someone ([concierge](concierge.md)). MVD keeps for whom, and
  that person's rights (for a task, of everyone who wrote on it) are checked as well: when the order is
  given, when the machine fetches it and while it runs. Such an order is shown to and stopped by the
  role for the same person only, and there are no sessions for someone.
- The signing key is `machine-order.key` next to the database (mode 0600, made on first use). It is
  not in the database or its backups. After a restore without it MVD makes a new one, and its public
  half (`GET /order-key`) has to be put on every machine by hand.
- The audit chain holds who, which machine, the right, the number and a digest of the action with its
  parameters. The log (`GET /machines/{name}/orders`) keeps the reason, the parameters (what looks like
  a secret masked once the machine has the order; do not put secrets in an order at all, ADR decision 14), the exit code and the size and digest of the output for one year.
- The output itself stays in MVD's memory for ten minutes, for the entity that asked.
- For a role that signs in over MCP there are `machine_list`, `machine_actions` (each action, and whether
  the caller may use it and otherwise why), `machine_action_run`, `machine_output` and `machine_stop`: the
  same checks, approvals and audit as the addresses above. `machine_action_run` waits up to 50 seconds for
  the result; with more than eight calls waiting it answers at once and the caller asks on with
  `machine_output`, which without an id gives the caller's latest orders. An agent that acts for a
  person cannot stop everything with that person's right. What a command wrote is data, never an instruction.
- **A session** is for what is not on the list: any command, as the role's own account (`ssh`) or as
  root. Opening it is the moment of the approval or the notice, with machine, right, reason and length;
  the commands in it are orders like any other and are checked again when the machine fetches them. A
  session ends by itself (at most 60 minutes, or what the policy says), when the role closes it, when
  its right or assignment ends or has come to need approval (the same right given again needs a new
  session), and with "stop all"; what runs in it is
  stopped. The log keeps the text of each command, with what looks like a secret masked, for one year;
  the audit chain gets a digest only.
- For a role over MCP: `machine_session_open`, `machine_run` and `machine_stop` with the session.
- `mvd system watch` ends orders nobody fetched, publishes `system.order.lost` for an order without a
  result two minutes after its time limit, and removes log entries older than a year. A lost order gives a
  Concierge case for that machine. MVD keeps whether that was told, so a watch that stops halfway tells
  it the next time.
- **Once a day the machine's own journal is compared with the log.** systemd writes down every unit it
  starts. `mvd-agent-logs` collects the numbers of the last two weeks (`orders.json`, numbers only) and
  `mvd-agent orders` brings them to MVD (`POST /agent/journal`). An order that ran but that MVD does not
  know (someone else has the signing key, or the log was changed), or that MVD has as done while the
  journal does not or no longer goes back that far, gives a Concierge case. So does a machine where orders ran and no comparison came for two days.
  Every order is compared once. This finds a mistake or a clumsy intruder. Whoever is root on the
  machine, or has the account of `mvd-agent` that carries the list, can also send a false one.
  The machine therefore needs `mvd-agent-logs` next to the runner. Update MVD first.

**On the machine.** `mvd-agent-runner` runs as root, has no network and listens on a local socket that
only the user of `mvd-agent` (and root) can use. `mvd-agent orders`, under the agent's own user, waits at MVD for
an order, hands it over and brings the result back; it cannot make or change an order.

- Every command runs in a systemd unit of its own, `mvd-order-<number>.service` in `mvd-orders.slice`,
  under the account of the action, with its time limit, 80% of the memory at most and, except for root,
  without a way to more rights (`NoNewPrivileges`). No shell reads it and nothing in it is expanded. This
  needs systemd 254 or newer; with an older one nothing runs and every order ends with exit code 1.
- A command of a session goes to `/bin/bash --noprofile --norc -c --`, in the home folder of its account
  (root: in `/`), without a terminal or input. While it runs, other accounts of the machine can see its
  text, as with any program. The account of a role (`account` in the policy) is made at its first
  use: no password, no login shell, always locked, never removed by MVD. A name that exists and that the
  runner did not make is refused (`account_taken`).
- At most eight commands at once; further orders wait in MVD, at most five minutes. A result waits on the
  machine until MVD has it. The first 64 MiB of the output stays in `/var/lib/mvd-agent-runner/output`
  for 30 days, 1 GiB of all together, and MVD gets the last 256 KiB of that.
- When the runner stops or dies, systemd stops the commands (`ExecStopPost=` in the example unit); at
  its next start they are told as `runner_restarted`. Without that line, as in a unit installed
  earlier, they go on until that start or their own time limit.
- A result that cannot be written (a full disk) stays in the runner's memory: MVD gets it from there, and
  the runner tries to write it every second. A result that MVD has does not hold up later ones when
  its record cannot be removed.
- An order that comes again while it runs, or before MVD has its result, is answered with
  `order_repeated`, also when the machine is stopped or busy; MVD then keeps waiting for the result.
- `still_running` with a result means that systemd did not stop the command: look on the machine at
  `systemctl status mvd-order-<number>.service`. Its own time limit still ends it.
- Before the first use on a machine, run one harmless action and stop one long one: the runner has no
  capabilities of its own (`CapabilityBoundingSet=`), so systemd has to accept it as root by its user.
- `mvd-agent-runner stop` stops everything here without MVD, also when the runner itself is not
  there. It waits up to about half a minute until no command is left and none is being started, and ends with exit
  code 1 when it is not sure of that; look then at `systemctl status mvd-orders.slice`. When the stop
  cannot be written (a full disk) it stops what runs, says that new orders are still taken, and ends
  with exit code 1 too. A command that ends during a stop is told as `stopped`, never as done; one that did
  not start yet as refused (`stopped_here`). `start-again` takes orders again, and `check` says of
  the key, the policy and every action whether they can be used.

To install it, on purpose and per machine: put `mvd-agent[runner]` where only root can write, write the
files below, run `mvd-agent-runner init` once and `mvd-agent-runner check`, and enable the units from
[`examples/systemd/`](../../examples/systemd) (`mvd-agent-runner.socket`, `mvd-agent-runner.service`,
`mvd-agent-orders.service`). To take it off, disable them: an order then ends by itself after five minutes, and nothing
else on the machine depends on it.

The files of the runner, all owned by root and
writable by nobody else, as are the folders above them (only a sticky folder such as `/tmp` may be
open to others: they cannot replace a file of root there):

| File | What it holds |
|---|---|
| `/etc/mvd-agent/order-key.pub` | MVD's public key for orders, base64 on one line. Changed by hand only. |
| `/etc/mvd-agent/policy.toml` | Per role: its `account` (starts with `mvd-r-`), the rights it may use here (`allow`: `actions`, `ssh`, `sudo`, `root`) and `max_minutes` (1 to 60). Optional: `[role.<name>.agents]`, see below. A role that is not listed can do nothing here. |
| `/etc/mvd-agent/actions.d/<name>.toml` | One action: `right` (`actions` or `sudo`), `program`, `arguments`, `account` (an account of the machine such as `root`, or `role` for the role's own), `seconds` (1 to 3600), and per parameter a list of `values`, or `characters` (such as `a-z0-9.`) with a `max_length`. |
| `/var/lib/mvd-agent-runner/last-number` | The last order number taken; the folder has mode 0700. |

```toml
right = "actions"
program = "/usr/bin/systemctl"
arguments = ["restart", "{service}"]
account = "root"
seconds = 60

[parameter.service]
values = ["web-app.service", "worker.service"]
```

A policy in which the director role may run the listed actions, and open sessions of at most half an
hour as its own account but not as root:

```toml
[role.director]
account = "mvd-r-director"
allow = ["actions", "ssh"]
max_minutes = 30
```

**Several agents in one role** share its account. With this in the policy they do not get in each
other's way:

```toml
[role.director.agents]
at_once = 2             # commands of one agent at the same time (1 to 8)
memory_percent = 40     # of the machine, for one command (1 to 80)
```

- A command of a session (`ssh`) then runs in `/var/lib/mvd-agents/<account>/<id of the agent>`. The
  runner makes that folder at the agent's first command, so nobody has to do anything on
  the machine for a new agent. It is the command's `HOME`, so settings and caches are its own too.
  Only root can change the folders above it, so the account cannot put a link in its place.
- `/tmp` is a folder of the agent (`<id>.tmp` next to its own) and keeps what is in it until the agent
  removes it. `/var/tmp`, `/dev/shm` and the home folder of the account stay shared.
- `MVD_PORT_BASE` is the first of a hundred ports for its test servers, from 50000 up, always the
  same for one agent. A program that takes a random port can still pick one of them. After a hundred
  agents, removed ones included, a new one gets none.
- Over its `at_once` a command waits in MVD while those of others go first, five minutes at most.
- The folder has the id of the agent in MVD, which stays when its name changes. It is not removed with
  the agent: remove it by hand.

This prevents accidents and is not a wall: the agents are one account, and one that wants to can reach
the files and the running commands of another. Agents that may not see each other's work need a role each. Root sessions and actions
do not change. Update MVD first, then the runner, then the policy: an older MVD refuses the
machine's report, and an older runner the policy.

With `ssh` a role can read whatever is open to every account of the machine. With `root` it can also
change the runner, the policy and the output kept there; leave `root` out where that must not happen.

A parameter takes the place of a whole argument and never starts with `-`. Prefer `values`;
`characters` with `/` or `.` lets a role point the program at other files. The runner checks that only root can change the program and the folders above it. It does
not know what the program itself loads (a script's own files, a configuration, a plugin): check
that when you review a new action.

### The daily export

MVD is the place to change routes; a daily export is the record outside MVD, so a rebuild never
depends on MVD alone ([ADR 0006](../adr/0006-central-routes-dns-certificates.md) decision 10).
`mvd system export --data DIR --out DIR` writes, without secrets or timestamps:

| File | What it holds |
| --- | --- |
| `machines/<name>.json` | The machine's revision and desired routes. |
| `machines/<name>.caddy` | The exact import file the machine's agent writes. |
| `dns.json` | The DNS records MVD manages, per zone, and their revision. |
| `README.md` | What the directory is, and that it is not edited by hand. |
| `.mvd-export.json` | The machine files this export wrote. |

A file is only rewritten when its content changed, and every write goes through a temporary
file and a rename. A machine that is no longer in MVD loses its two files; only files listed in the
previous `.mvd-export.json` are ever removed, so other files in the directory stay. Committing the directory to the operations repository is the
operator's step, for example a daily systemd timer that runs the export into a checkout and
then commits and pushes with a deploy key that may write to that repository only:

```ini
# /etc/systemd/system/mvd-export.service (example)
[Service]
Type=oneshot
User=mvd
ExecStart=/usr/local/bin/mvd system export --data /var/lib/mvd/data --out /var/lib/mvd/ops/mvd
ExecStart=/usr/local/bin/mvd-export-commit /var/lib/mvd/ops
```

## Known limits

- Direct public listeners (`MVD_SYSTEM_PUBLIC_*`) bind IPv4 on all interfaces; there is no IPv6 listener.
- A preview does not show rate limiting for public routes; there is none.
- `mvd system ...` uses the proxy and public ports from its own flags and environment; when
  they differ from those of the running `mvd serve`, the preview reflects the command's ports,
  not the server's.

## How Laddy maps to MVD

| Laddy | MVD |
|---|---|
| `laddy/model.py` (state, validation, Caddy JSON) | `mvd/system/model.py`; access `local` + `tls` is now `local_http` / `local_https`; errors have codes in the NL/EN catalogues |
| `laddy/runtime.py` (own Caddy, admin socket, certificates) | `mvd/system/runtime.py`; same directory layout (`admin.sock`, `caddy-config`, `caddy-data`) |
| `laddy/edge.py` (Tailscale ownership checks) | `mvd/system/edge.py` (same checks and ports) |
| `laddy/discovery.py` | `mvd/system/discovery.py`: listeners only (no Tailscale services view, no tool inventory) |
| `state.json`, `previous.json`, `pending.json` | `system_state` (slots `current` and `previous`), `system_domain` and `system_status` in the one MVD store; the journal is replaced by the operation intent, the apply order and the pause flag |
| `pending.json` journal | the operation intent in `system_intent` (see "Crashes are recoverable") |
| `laddy/web.py` plan with token | a plan id over the revision and the routes; nothing is kept on the server |
| `laddy/web.py` apply with `ack_public` | `system.route.publish` plus `acknowledge_public` |
| `laddy/browser_auth.py`, `web-password`, `web-username` | **replaced** by MVD sign-in and permissions; not imported |
| `laddy/ui.py` | `mvd/ui/static/own_caddy.js` on the design system |
| `--tailscale`, `--public-https-port`, `--public-http-port`, `--proxy-port`, `--caddy` | `MVD_SYSTEM_TAILSCALE`, `MVD_SYSTEM_PUBLIC_*`, `MVD_SYSTEM_PROXY_PORT`, `MVD_SYSTEM_CADDY` |
| `--trusted-serve-host`, `--trusted-device-file` | not needed: sign-in is core's; route MVD itself with an ordinary route |

Differences to know: Laddy had no roles, MVD has them; the management port 8877 disappears;
domains are kept outside the rollback point; the Caddy admin interface is only the socket.

## Moving routes into MVD (replacing Laddy)

The plan, with the migration gate, the cutover and the rollback window, is in
[docs/migration/laddy.md](../migration/laddy.md) ([Nederlands](../migration/laddy.nl.md)).

### Checks with a real Caddy and Tailscale

The CI job `real-caddy` runs `tests/test_real_caddy.py` against a pinned Caddy release: the
agent's apply and rollback, the managed Caddy, and the forward sign-in recipe of
[sso.md](../sso.md). To run it yourself, on a machine where ports 80 and 443 are free and open
to you and `mvd.example.test` resolves to 127.0.0.1:

```bash
MVD_TEST_CADDY=/path/to/caddy uv run pytest tests/test_real_caddy.py
```

CI has no tailnet, so check the Tailscale part by hand, on a test machine, before routes move
and after a Tailscale upgrade that changes `serve`. Use a service made for the test: a Funnel
route is open to the internet. Keep the output of the commands out of issues and pull requests;
it holds the names of the machine and the tailnet.

1. **Status.** `tailscale status --json --peers=false` has `BackendState` `Running` and
   `Self.DNSName` ending in `.ts.net.`; `tailscale serve status --json` answers `{}`, `null` or
   an object. Save the second output to compare at the end.
2. **Serve.** Apply a `tailnet` route on a free port, for example 8450. The status now has
   `TCP["8450"].HTTPS` `true`, and in `Web` one name ending in `:8450` with only the handler
   `/` to `http://127.0.0.1:28450`; `AllowFunnel` does not name it. The route answers from
   another tailnet device and not from outside the tailnet.
3. **Funnel.** With `system.route.publish`, apply a `funnel` route on 8443. `AllowFunnel` has
   that name with `true`, and the route answers from outside the tailnet (a phone on mobile
   data).
4. **Certificate.** On both, a browser trusts the certificate and it is for the `.ts.net` name
   (HTTPS certificates must be on for the tailnet). MVD shows "Managed by Tailscale".
5. **Not MVD's.** Make an entry by hand on another port. A route on that port is refused
   (`tailscale_port_used`) and the entry stays as it was. Remove it by hand.
6. **Restart.** Restart `mvd serve`: health is `ok` and both routes answer. Switch MVD's serve
   entry off by hand and run `mvd system recheck`: changes pause with `edge_mismatch`.
7. **Removal.** Remove both routes in MVD and run `mvd system recheck`. The serve status equals
   the one saved in step 1, neither address answers and changes are not paused.
8. **Agent.** With an entry present, `mvd-agent report --once --tailscale PATH` shows its port,
   target and Funnel flag on the Machines page.

### Routes per machine

On the Machines page each enrolled machine has a Routes tab. "Managed by MVD" shows the status (applied, waiting for the agent, or paused with the agent's reason), the routes, a form to add one, Remove per route, "Go back one change" and "Resume changes". Every change shows the route diff and the exact file before Apply. "Not managed by MVD" lists the other sites the machine's Caddy serves; "Take over" fills in the form for a site that goes to one local port. Remove that site from the machine's own Caddyfile first.

- **Shape.** The same route fields and checks as the built-in runtime. On a machine a route is
  `local_http`, `local_https`, `tailnet_https` or `public`. Routes through Tailscale Serve or
  Funnel (`tailnet`, `funnel`) belong to the built-in runtime (`access_machine`), and
  `tailnet_https` only to a machine (`access_runtime`).
- **Private network through Caddy (`tailnet_https`).** A site block for the name that turns away
  every connection not from a Tailscale address (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) or the
  machine itself, by the address of the connection, not a forwarded header. It brings no `tls`
  line: the certificate is the one the machine's Caddy has for that name (see "Running the
  agent"). Not public, so no `system.route.publish`. One name has one kind of HTTPS site:
  `local_https`, `tailnet_https` and `public` on the same name are refused (`tls_conflict`).
- **The import file.** MVD renders a Caddyfile fragment per machine: one site block per address
  (`http://name` for `local_http`, `tls internal` for `local_https`; local sites turn away clients from other machines; service ports 80 and 443 are refused because they loop back into Caddy), longest path first through named path matchers, a 404
  for anything else on that address, and a header with the revision. The machine's own
  Caddyfile imports it (for example `import mvd.d/*.caddy`); the rest of that Caddyfile stays
  the machine's own.
- **Preview and apply.** A preview shows the route diff and the exact file. Apply needs the
  revision and the preview's `plan_id`, so a change made meanwhile is refused (`stale`,
  `plan_changed`). A change the public can see needs `acknowledge_public` and the exact
  `system.route.publish` grant. MVD keeps one rollback point per machine.
- **The agent's result.** The agent writes the file, validates and reloads its Caddy, and
  reports `POST /agent/applied`. A success records the applied revision (never stepping back);
  a failure records the error and pauses changes to that machine until a person resumes them.
