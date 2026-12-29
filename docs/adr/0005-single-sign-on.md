# ADR 0005: One sign-in for every estate service

- Status: proposed, 18-12-2026. Built: step 1 (OpenID Connect, service registry,
  `core.service.use`, back-channel sign-out) and step 2 (forward sign-in with the proxy
  recipe), described in [docs/sso.md](../sso.md). Not built: the emergency door and runbook per service (decision 9), a post-quantum
  signature (decision 10), and steps 3 and 4 (the pilot and the other services)
- Builds on: [ADR 0001](0001-mvd-monorepo.md) decision 4 (one sign-in, owned by `core`),
  [ADR 0002](0002-connections.md) (connections), [ADR 0003](0003-roles-and-entities.md)
  (roles, groups, grants)
- Nederlands: [0005-single-sign-on.nl.md](0005-single-sign-on.nl.md)

## Context

The maintainer's rule: MVD works with a single sign-in, and signing in to MVD is signing in to
every service that belongs to the estate. ADR 0001 already gives one sign-in to everything
*inside* MVD, but it also says that services keep their own sign-in until they move. Several web
interfaces of the estate will live outside MVD for a while or for good: the hub until it moves,
the voice relay, the visitor statistics, third-party tools behind the estate proxy. Today each
has its own login, its own passkeys and its own sign-out.

## Decision

1. **MVD is the estate's identity provider for people.** `core` adds OpenID Connect on top of
   its existing OAuth server: authorization code with PKCE (S256), the `openid` scope, an ID
   token, discovery (`/.well-known/openid-configuration`) and a key set (`/oidc/jwks`). A
   person signs in once to MVD (passkey, as today) and is not asked again by any connected
   service while that sign-in lives.
2. **A service is a registered client, never self-registered.** The maintainer (or a role with
   `core.service.manage`) registers each service with its exact redirect addresses and its
   sign-out address. A service that can keep a secret is a confidential client; its secret is
   stored as a digest, the plain value shown once. Dynamic registration stays limited to MCP
   clients (ADR 0003 decision 9a).
3. **Who may use a service is a grant.** Each registered service has the action
   `core.service.use` with scope `service:<name>`, granted like any other right: to a person, a
   group or a role (ADR 0003). Without it, MVD refuses at sign-in and the service never sees the
   person. A service learns only what it needs: a stable, per-service subject id (not the MVD
   principal id) and the display name. No e-mail address unless the service cannot work without
   one. **What somebody may do inside a service is decided by the service itself** (changed
   29-12-2026; before, MVD would pass on roles per service). MVD only says who it is and that
   they may come in.
4. **Forward sign-in for services without sign-in code.** For a web interface that has no
   OpenID Connect support, the estate proxy asks MVD before every request
   (`/api/core/forward-auth`, the proxy's forward-auth feature). MVD answers yes with an opaque
   user id and name in headers, or sends the browser to the MVD sign-in. The service gets its
   own host-bound cookie through a one-time code exchange; MVD's own session cookie never
   leaves MVD's host. The upstream accepts those headers only from the proxy.
5. **One session, one sign-out.** Service sessions last at most one hour and are renewed
   silently while the MVD session lives. Signing out of MVD (or the maintainer ending a
   session or revoking a grant) ends them: OpenID Connect clients get a back-channel
   sign-out, and forward sign-in checks the MVD session again at least once a minute. A
   sign-out message keeps the same `jti` when MVD sends it again, so a service can ignore a
   repeat (changed 29-12-2026; before, every try had its own `jti`).
6. **Strength travels with the sign-in.** The ID token says how the person signed in (`amr`,
   `acr`: passkey or second step) and when (`auth_time`). A service that needs a fresh passkey
   for a risky step asks with `max_age`; MVD then asks for the passkey, not the service.
7. **Agents are unchanged.** This is for people in a browser. Agents and AI services keep
   bearer tokens and OAuth for MCP; a service an agent calls gets its credential through a
   connection (ADR 0002), never through a person's sign-in.
8. **MVD is an option, next to another way in** (changed 28-12-2026; before, the old login went
   off in the end). One service at a time gains the MVD sign-in next to its own. Each existing
   account is linked to a principal once, by the person signed in to it (no automatic linking by
   name or e-mail). The service's own sign-in keeps working, and a service that is not ready
   stays as it is. [connect-app.md](../connect-app.md) says how.
9. **A way in when MVD is down.** For a service with its own sign-in that is the other way in of
   decision 8. A service without one, behind forward sign-in, keeps an emergency door for the
   maintainer: off by default, enabled only from the machine itself, and visible in a log. The
   [runbook](../emergency-door.md) says how to open and close it.
10. **Keys and encryption.** ID tokens are signed with Ed25519 keys kept by `core` (private key
    encrypted at rest, rotated yearly, old key published until its tokens expired). When JOSE
    has a settled post-quantum signature (ML-DSA), MVD adds it next to Ed25519 (house rule on
    post-quantum encryption). Transport stays TLS with the hybrid post-quantum key exchange.

## What this ADR does not decide yet

- Which public products with their own end users (such as the training apps) use MVD for their
  maintainer's sign-in only, and when. Their end users keep their own accounts.
- The order of the services after the first one; the first is the one with the simplest
  login, as a pilot.

## Consequences

- One passkey and one sign-out for everything; access to a service is a visible grant in MVD.
- Taking away the grant, or signing out of MVD, closes the way through MVD only. Who has an account
  with its own sign-in at a service is kept out there.
- MVD becomes a dependency for every connected service's sign-in. Health and backups of MVD
  matter more, and decision 9 keeps a way in when MVD is down.
- A service that moves into MVD later simply drops its client registration.

## Build order

1. `core`: OpenID Connect on the OAuth server (ID token, discovery, key set, signing keys),
   service registry, `core.service.use`, back-channel sign-out. Codex review (security).
2. `core`: forward sign-in endpoint and the proxy recipe. Codex review.
3. Pilot: one service on the test machine, with its emergency door and runbook.
4. The remaining services one by one, each on the maintainer's go.
