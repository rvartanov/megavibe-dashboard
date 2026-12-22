# Migration plan: Laddy into the system domain

[Nederlands](laddy.nl.md)

Status: proposed. This is the plan that the
[ADR 0001 migration gate](../adr/0001-mvd-monorepo.md#migration-gate-per-service) asks for
before Laddy (repository `laddy-the-caddy`) may be switched off. It follows
[ADR 0006](../adr/0006-central-routes-dns-certificates.md): the machine's own Caddy stays and
serves the routes, MVD keeps the desired routes, and the machine's `mvd-agent` writes them into
that Caddy. It is a procedure; it says nothing about which steps a given machine has had.
Examples use made-up names only (`server-a`, `app.example.test`).

## What moves

- Laddy's **routes** (`state.json`), entered again as routes of the machine in MVD.
- Laddy's list of **domains**, entered again on the System services page.
- Site blocks that someone wrote by hand in the machine's Caddyfile, where MVD is to manage them.

There is no import command: routes move one at a time, each with a check. Not moved: Laddy's own
Caddy with its certificates and local certificate authority, its rollback point
(`previous.json`), its page and its password.

A Laddy route becomes, on a machine:

| Laddy access | In MVD | What changes for clients |
| --- | --- | --- |
| Local HTTP | `local_http` | Laddy's port (8780 by default) becomes port 80 of the machine's Caddy |
| Local HTTPS | `local_https` | Port 8781 becomes 443, and another local certificate authority signs: clients trust the one of the machine's Caddy instead |
| Private Tailnet | `tailnet_https` | The `.ts.net` name with a port becomes a DNS name of your own on port 443; or keep it as a Tailscale entry, see below |
| Public Funnel | none | A machine has no Funnel routes: keep it as a Tailscale entry, or choose `public` with a name of your own |
| Direct public | `public` | The name stays; public ports 80 and 443 must reach the machine's Caddy |

**A Tailscale entry kept by hand.** Laddy's Serve and Funnel entries point at Laddy's own Caddy
(Tailscale port plus 20000), so they stop working when Laddy stops. To keep such an address, an
entry of Tailscale's own points straight at the service. MVD only reports it. Mind the path:
Laddy answered 404 outside the route's path, while an entry on `/` opens the whole service. For
a route on `/app` make an entry for that path only, and check that another path does not answer.

## The migration gate, point by point

1. **Credentials and authority.** Laddy has one management password (`web-password`,
   `web-username`) and no users, roles or tokens. It is **not carried over**. Whoever manages
   routes gets an MVD account with the role `system-operator`; only a person who may make a route
   public also gets the grant `system.route.publish` by name. Laddy's list of allowed devices
   is not needed: MVD checks the person. The agent has a token of its own that reaches one
   machine only.
2. **Passkeys.** Does not apply: Laddy has none.
3. **Passwords and sessions.** The password does not move (point 1), a stated exception to the
   password promise of ADR 0001. Laddy's sessions live in memory for at most an hour; people
   sign in to MVD with their own account.
4. **OAuth.** Does not apply: Laddy has none.
5. **Legacy interfaces.** Laddy has pages and forms, no API for other programs. Its page (port
   8877 by default) is not served by MVD; bookmarks move to the System services page. What clients do use
   are the **addresses of the routes**: a public name stays the same, the others change as in the
   table above, so step 1 lists who uses each.
6. **Deliveries.** Does not apply: Laddy sends no webhooks, mail or queued work.
7. **Data and rollback.** Laddy's state directory is copied before the first change and kept
   until the rollback window of 14 days is over. See "Cutover" and "Rollback".

## Before the cutover

1. **Inventory.** Write down every route of Laddy (name, path, service port, transport, access,
   Tailscale port), who uses it and what it becomes in the table above; the domains; the flags
   Laddy runs with; and `tailscale serve status`. Keep the list outside this repository.
2. **Smoke test** on a test machine with synthetic routes, against a real Caddy and Tailscale
   ([#14](https://github.com/rvartanov/megavibe-dashboard/issues/14)): one route of each access
   type, a refused configuration (the previous file comes back and MVD pauses), and going back
   one change.
3. **Rehearse** the steps below once on the test machine with a Laddy that has synthetic routes,
   including the rollback, and time them.
4. **The machine.** Make the machine in MVD, enrol it and run the agent with `--managed-file`
   ([Running the agent](../domains/system.md#running-the-agent)). Its Caddyfile imports the
   managed file and provides the certificates for private-network names. Done when the System
   services page shows the agent's report and no pause.
5. **DNS** for new names points at the machine before their route is made.
6. **The daily export** ([the daily export](../domains/system.md#the-daily-export)) runs, so the
   routes are also recorded outside MVD.

## Cutover

Do this on a quiet moment, with nobody else changing routes.

1. **Copy.** Stop Laddy, copy its whole state directory to a private place (it holds the
   password and private keys), and start it again with the same flags. From here nobody
   changes routes in Laddy except as below.
2. **Domains.** Add Laddy's domains to the list on the System services page.
3. **Local and private-network routes, one at a time.** Laddy's Caddy has its own ports, so both
   can serve the route side by side. Preview and apply the route in MVD, wait until the machine
   shows "Applied on the machine", check the new address from a device that may use it and from one that may
   not, then move its clients. The Laddy route may stay until Laddy stops.
4. **Tailscale entries to keep.** Remove the route **in Laddy**: it takes away only an entry it
   can prove is its own. Then make the entry that points straight at the service on the same
   port, and check it, also outside the route's path. The gap is the time between the two.
5. **Hand-written site blocks.** The machine's Caddy refuses the same name twice: with a block
   and a route for one name the agent reports `caddy_invalid`, puts the previous file back and
   MVD pauses the machine. So keep a copy of the Caddyfile, remove the block **without
   reloading**, and apply the route: the agent's reload switches both at once. "Take over" on the System
   services page fills in the route, and the review asks you to confirm that the block is gone.
   If the apply fails, put the block back in the Caddyfile and reload before you resume changes; then go
   back one change in MVD before you try again. A block may serve more names: take only this name
   out. If the change needs approval, touch the Caddyfile only after the approval. After a
   successful switch MVD holds the only route, so put the block back before you go back a change.
6. **Direct public routes, together.** Public ports 80 and 443 go either to Laddy's Caddy or to
   the machine's, so all direct public names switch in one go. First apply all of them in MVD
   (a public change needs an explicit confirmation). Then point the port delivery at the
   machine's Caddy. It requests new certificates only once port 80 or 443 reaches it, so expect
   a short time without a valid certificate. Check every name from outside.
7. **Stop Laddy** and disable its unit, once every line of the inventory is checked. Do not
   remove it. Check that no Tailscale entry still points at a port of Laddy, and that every
   address answers. The rollback window starts now.

## Rollback

The window is **14 days** from step 7. In it, Laddy's program and state directory and the copy
stay in place, and every route change in MVD is noted so it can be repeated in Laddy.

- **One route.** "Go back one change" on the System services page restores the routes before the last
  change of that machine. Older ones are corrected by hand.
- **Everything.**
  1. Start Laddy with the same flags and its **current** state directory. Its local routes serve
     again on the old ports.
  2. Add the Tailscale routes back **in Laddy**, after removing the entries made by hand on
     those ports: Laddy does not take over a port that is in use.
  3. Repeat in Laddy the changes made in MVD since step 1. This is the data written after the
     cutover.
  4. Point public ports 80 and 443 back at Laddy's Caddy and check every name from outside.
  5. Remove the routes from the machine in MVD, then put the hand-written site blocks back and
     reload. To leave MVD on this machine altogether, also stop the agent and remove the import
     line.
- **Do not put the copied state directory back while its Tailscale entries are gone.** Laddy
  compares them at the start; when they differ it pauses and its Caddy serves nothing. The copy
  is for a damaged state directory only; then restore the entries first, exactly as they were.
- If MVD is not reachable, the machine's Caddy keeps serving the last applied file; nothing has
  to be rolled back for that.

After 14 days without a rollback, on the maintainer's word: remove Laddy's unit, program, state
directory and copy (they hold private keys), take Laddy's old certificate authority out of the
clients that trusted it, and archive the repository with a pointer to MVD.

## An install without its own proxy

On a single machine without a system Caddy, MVD can run the managed Caddy itself
([settings](../domains/system.md#settings)). Its access types are then Laddy's (`tailnet` and
`funnel` included), so addresses can stay the same. It uses the same default ports and the same
Tailscale targets as Laddy, so the two cannot run side by side: remove Laddy's Tailscale routes
in Laddy, stop Laddy, start MVD with the runtime and apply the routes. A Tailscale entry of Laddy
that is left behind makes MVD pause (`edge_orphan`).
