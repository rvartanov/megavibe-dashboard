# Plan: the production install

[Nederlands](production.nl.md)

Status: proposed. MVD runs today as a test install on a private machine, reachable over the
private network only. This plan moves it to the production server and opens it to the
internet, so that the services which need outside access (monitoring that must not measure
from a home line, OAuth for MCP clients, webhooks, later the hub) can move in. Names are
placeholders: `test-host`, `prod-host`, `mvd.example.test`.

## Why now

- Monitoring must measure from the production server, not from a home connection: when the
  home line drops, every check would fail and no alert could leave. The Argos cutover
  ([monitoring](../domains/monitoring.md#migrating-a-running-argos)) waits for this install.
- AI services outside the private network (MCP over OAuth, ADR 0003) cannot reach the test
  install.

## Decisions

1. **Where.** On `prod-host`, the production server, as its own system user with its own data
   directory, behind the server's existing reverse proxy. One install: one portal, one sign-in.
2. **The address stays the same.** `mvd.example.test` moves from the private address of
   `test-host` to the public entrance of `prod-host`. Passkeys are bound to the host name, so
   every passkey keeps working; nobody signs up again.
3. **The vault.** Option A (proposed): the vault moves along, still its own encrypted file
   with its own master key, the key delivered as an encrypted systemd credential and never
   stored next to the data. Option B: the vault stays on `test-host` as a small separate
   install reachable over the private network only. B keeps secrets off an internet-facing
   machine but brings a second install, a second sign-in path and a cross-host dependency.
   The maintainer chooses; until then nothing of the vault moves.
4. **Public and private parts.** The sign-in page, the OAuth and OIDC endpoints, `/mcp` and the
   forward-auth endpoint are public (they are what outside clients need). Everything else
   still needs a session or a token, as now. The administrative side may additionally be
   limited by region at the server's firewall (the estate's geo-block, P2), never by a second
   sign-in.
5. **Test install.** After the cutover the test install stops serving the old address and
   becomes the place to rehearse upgrades again, with synthetic data only.

## Security baseline (public tier)

- TLS at the entrance with the post-quantum hybrid key exchange (rule 3f), HSTS, the
  security headers MVD already sends, no directory listings, request size limits.
- Passkey sign-in only for people; tokens for services, as now. One-time sign-in links stay
  operator-only (`mvd link` on the server).
- The service runs unprivileged with systemd hardening (no new privileges, private tmp,
  protected home and system, a write path for its data directory only).
- Rate limits on the public endpoints at the proxy; failed sign-ins and token use stay in the
  audit log.
- A secret scan and the privacy check stay green; the install files live in the operations
  repository, not here.

## Steps

1. **Prepare `prod-host`.** System user, data directory (0700), unit file with hardening,
   proxy site for `mvd.example.test` pointing at the loopback port, but not yet in DNS.
   Install the release that the test install runs, from a pinned commit.
2. **Rehearse.** Copy the test install's data directory (and, for option A, the vault file)
   to `prod-host` under a scratch name; start it on another loopback port; check with a
   token: `/api/core/me`, the roles, the vault list (option A), the audit chain
   (`mvd audit verify`). Copy it back the same way (the rollback path) and time both. Remove
   the scratch copies.
3. **Freeze and copy.** Announce a short window. Stop the test install (write freeze), make a
   consistent copy (SQLite backup API, not a file copy of a live database), move it to
   `prod-host`, start production.
4. **Switch the address.** Point `mvd.example.test` at the public entrance. Check sign-in with
   a passkey, the MCP endpoint from an outside client, and forward-auth for every service that
   uses single sign-on (their proxies now point at the new origin; the cookie and callback
   stay the same because the host name is the same).
5. **Clients.** Anything that called the test install over the private network (vault clients
   of the compatibility API, feeds) gets the new address. For option B the vault clients do
   not change.
6. **Monitoring.** Then the Argos cutover runs on production as written in the monitoring
   plan.

## Backups and monitoring

- Nightly backup of the data directory (and the vault file, without its key) into the
  estate's backup chain; a restore test on the test install before the cutover.
- MVD's own health endpoint is watched from outside the server, so a dead MVD is noticed even
  though MVD does the monitoring.

## Rollback

Rollback is the cutover in reverse, so no state from the window is lost: stop production
(write freeze), make a consistent copy of its data directory (and, for option A, the vault
file) with the SQLite backup API, put it on `test-host` with the same release, start it and
point the address back. Passkeys, tokens, grants, vault entries and incidents made in
production come along because the whole database does; the audit log alone could not rebuild
them. The rehearsal in step 2 also runs this reverse copy once and times it.

Only if production's data cannot be read at all does the test install start from its copy
taken at the freeze; everything made in production during the window is then lost and listed
for the maintainer from the last nightly backup. The window is 14 days; after it the frozen
copy on the test install is removed.
