# ADR 0006: Routes, DNS and certificates managed centrally, applied by the machine agent

- Status: proposed, 19-12-2026 (design only; nothing is built from this ADR yet)
- Builds on: [ADR 0001](0001-mvd-monorepo.md) decision 10 (mvd-agent),
  [ADR 0003](0003-roles-and-entities.md) (roles, grants, risky actions),
  the [system domain](../domains/system.md) (the rewrite of Laddy)
- Changes: the system domain's model of "MVD runs its own Caddy on its own machine"
- Nederlands: [0006-central-routes-dns-certificates.nl.md](0006-central-routes-dns-certificates.nl.md)

## Context

The maintainer's design (19-12-2026): Laddy inside MVD is the management of DNS, routes and
certificates for the whole estate. The local Caddy on each machine stays. The mvd-agent on each
machine tells MVD what that Caddy serves, and MVD changes the local configuration through the
agent: MVD → agent → local Caddy.

The system domain as built manages only a Caddy instance of its own, on the machine where MVD
runs, and never touches a system Caddy. The production install runs MVD behind the server's own
proxy, and the other machines (the home server, the development desktop) each have their own
proxy. So the current model reaches none of the routes that matter.

## Decision

1. **MVD holds the desired state; the machine applies it.** The system domain keeps, per
   machine, the routes it manages (host, path, backend port, transport, access type, Tailscale
   port), with the revision, rollback point, intents and pause that exist today. Each machine
   runs `mvd-agent`, which applies the desired state to the local Caddy and reports back what
   is really served. MVD never logs in to a machine and never runs a command there.
2. **The agent pulls; nothing listens on the machine.** The agent connects to MVD over HTTPS on
   the private network with its own token (a principal per machine, role `machine-agent`,
   scoped to `machine:<name>`). It long-polls for a new revision, so a change lands in seconds.
   The token reaches only its own machine's desired state and reports; it cannot read other
   machines, the vault or any other domain. Enrolment: the operator creates the machine in MVD,
   gets a one-time enrolment code, and runs `mvd-agent enrol` on the machine, which stores the
   token in a file only the agent user can read.
3. **The local Caddy stays, and only one part of it is MVD's.** The machine's own Caddyfile
   imports one file that the agent owns (for example `import mvd.d/*.caddy`); everything else in
   the configuration stays hand-written and is never changed by the agent. A change goes:
   candidate file → `caddy validate` on the full configuration → atomic replace, keeping the
   previous file → reload → a request per changed route → report. A failed validation, reload or
   check puts the previous file back and reloads again, and the change is reported as failed;
   MVD then pauses changes for that machine, as today.
4. **The agent can do a fixed list of things, nothing else.** Read the Caddy configuration
   (`caddy adapt`), the listening ports and the certificates in Caddy's storage; write its own
   import file; validate; reload the Caddy service; set or remove the Tailscale Serve and Funnel
   entries on the ports MVD owns. No free-form commands. It runs as its own system user with
   write access to its import directory only and a single permission to reload the Caddy
   service.
5. **Existing hand-written routes are shown, then adopted by choice.** The agent reports every
   site in the local configuration. MVD shows those it does not manage as "unmanaged", read only.
   Adopting one is an explicit change: MVD adds it to the desired state, the agent writes it to
   its file, and the operator removes the hand-written copy in the same reviewed step. Until
   then MVD leaves it alone.
6. **DNS is managed by MVD directly.** DNS is an API at the provider, not a machine, so the
   system domain talks to it itself, with the provider key kept in the vault (security domain)
   and reached through a connection (ADR 0002). MVD reads the whole zone, shows every record,
   and changes only records it manages; records it does not manage are shown and left alone. A
   change is previewed as a diff, applied, read back and audited. Adding, changing or removing a
   record that resolves for the public is a risky action (`system.dns.publish`, exact grant);
   private records (addresses on the private network) need `system.dns.manage`. A route can
   propose its DNS record in the same change.
7. **Certificates stay with the machine; MVD watches them.** Each local Caddy keeps getting and
   renewing its own certificates (ACME, or Tailscale for private names). The agent reports per
   host the issuer and expiry; MVD shows them per machine and monitoring raises an alert before
   expiry. MVD issues no certificates and holds no private keys.
8. **Changes keep today's rules.** Preview before apply, revision checks, rollback to the
   previous state, `system.route.publish` for anything that makes a route public, audit entries
   without host names, a pause on conflict. These now apply per machine.
9. **The machine running MVD is just one of the machines.** On the production server the agent
   manages that server's own proxy like any other machine. The built-in "own Caddy" runtime
   stays only for a single-machine install without a system proxy (the product case); this
   estate does not use it.
10. **Recorded outside MVD, too.** Once a day the system domain exports the desired state per
    machine and the managed DNS records (no secrets) to the operations repository, so a
    rebuild never depends on MVD alone. MVD is the place to change; the export is the record.
    This replaces the rule that production routes are only edited in Git.
11. **Laddy retires into this.** Laddy's routes move to the desired state of the machine it runs
    on, applied by that machine's agent to its local Caddy; Laddy's own Caddy instance and page
    stop after the migration plan's rollback window.

## What this ADR does not decide yet

- Which DNS providers besides the current one; the first is the provider the estate uses now.
- Public entrance for MVD itself (separate decision); nothing here needs one, since agents
  connect over the private network.
- Machine checks for monitoring through the agent: the same agent and token carry them, under
  their own actions, in a later step of [#54](https://github.com/rvartanov/megavibe-dashboard/issues/54).

## Consequences

- The agent moves forward in the order: it is needed before Laddy can retire.
- The system domain gains a machine dimension: routes, status, pause and audit per machine.
- A stolen agent token can change only that machine's import file and its MVD-owned Tailscale
  ports, and every change shows up in MVD's audit and the daily export.
- The current own-Caddy runtime and its Tailscale checks are reused inside the agent rather
  than thrown away.

## Build order

1. Agent protocol and enrolment: machine principal, token, long-poll, report endpoint.
2. Read only: the agent reports sites, listeners, certificates and Tailscale entries; MVD shows
   them per machine (all "unmanaged").
3. Managed import file: preview, apply, rollback, pause per machine; adoption of a hand-written
   site.
4. DNS read only, then DNS changes with preview, read-back and audit.
5. Daily export to the operations repository.
6. Laddy migration plan and cutover; Laddy off after the window.
