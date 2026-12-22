# ADR 0001: MegaVibe Dashboard (MVD) as one monorepo and one app

- Status: accepted by the maintainer, 11-12-2026
- Replaces: the module-per-repository model of [design page 17](../history/led/design/17-module-contract.md)
  and the "own repositories" decision of 11-12-2026.
- Nederlands: [0001-mvd-monorepo.nl.md](0001-mvd-monorepo.nl.md)

## Context

LED (Luxor Estate Dashboard) was designed as a light umbrella with modules in separate
repositories: the hub (simple-a2a-hub), the Secrets Service (simple-ai-secrets-manager),
Laddy (laddy-the-caddy), Argos and a per-machine agent. Each module grew its own sign-in, its
own permission model, its own HTTP stack and its own look. Keeping five sign-ins, five
permission models and five release trains in step costs more than it gives, and the
maintainer wants one dashboard for the whole estate.

## Decision

1. **One repository, one app, one release.** LED becomes the MegaVibe Dashboard (MVD), in the
   private repository `megavibe-dashboard`. It goes public under MIT after early development,
   after a privacy check of the whole history. Installing parts separately is not a goal.
2. **Domains, not modules.** The app is one Python package `mvd` with a sub-package per domain:
   `communication`, `docs`, `security`, `monitoring`, `system`, `ai`, plus `concierge` and `ui`
   (shell and Reception). `studio` and the private domains (Memory, House, Lounge) come later
   as domains in the same package.
3. **Only `core` is shared.** A domain imports `mvd.core` and itself, nothing else. Only
   `mvd.app` (the assembly) imports all domains. A test reads every import and fails on a
   crossing. Domains tell each other things through core events, never through internals.
4. **One sign-in, owned by `core`.** People sign in with passkeys (WebAuthn); agents use bearer
   tokens; MCP clients use OAuth on top of the same identities. Tokens are stored as SHA-256
   digests, the format the hub already uses. Where a source service has passwords today, `core`
   verifies them with the stored hash and its original parameters for as long as they are in
   use; passkeys stay the way forward. Until the hub moves, the old services keep their own
   sign-in; a domain that has moved into MVD uses `core` sign-in from day one.
5. **One permission model.** Each domain registers its actions (`monitoring.incident.close`)
   with a risk level (`read`, `write`, `risky`). Role templates bundle action patterns, so the
   maintainer does not set hundreds of switches. Grants give a role or a single action to a
   person or agent, optionally limited to a scope (a folder, a domain object). Default is deny.
   Every write or risky action is written to the hash-chained audit log. Private domains are
   shielded by the same grants from day one.
6. **One HTTP stack.** FastAPI with uvicorn, as in VibeSynergy. JSON API under
   `/api/<domain>/`, an OpenAPI description, one MCP server at `/mcp` whose tools come from the
   same action registry, and `/health` in one status shape (`ok`, `warning`, `down`, a reason
   and a time).
7. **One look.** The interface follows VibeSynergy: the vendored MegaVibe design system,
   plain ES modules without a build step, a CSP without `eval`, Dutch and English, dates
   `dd-mm-yyyy` and 24-hour times, WCAG 2.2 AA, phone first. The LED hotel theme is dropped;
   logos and avatars follow VibeSynergy's visual language. The Concierge is a fixed chat panel,
   like the chat in VibeSynergy.
8. **AI is a layer, not a dependency.** Everything works without AI. The Concierge (and any
   agent) acts only through the same actions and permissions as a person; text never grants
   authority.
9. **Storage.** One SQLite database per installation (WAL, strict file modes, ordered
   migrations per domain, the backup marker) and the hash-chained audit log, both from the
   LED foundation. The security domain keeps its secrets encrypted under its own key
   (the Secrets Service envelope format). The key lives outside the repository and outside the
   database, with the same custody, backup and recovery as today. Other domains reach secrets
   only through security actions and grants; inside one process that is an application rule,
   not an operating-system boundary, and the tests check it.
10. **mvd-agent.** The only part installed separately, because it runs on other machines: one
    small program per machine (checks, the tunnel to the machine, estate peers). It lives in the same
    repository as a uv workspace member (`agent/`) and ships in the same release. It reaches MVD
    over HTTPS with its own token.
11. **Existing code is reviewed and rewritten, not copied.** Each source repository is ported
    one domain per pull request, onto `core` and the permission model. Useful tests come along.
12. **Migration is transparent and per service** (Argos, then Laddy, the Secrets Service, and
    last the hub with the estate wiki). The same addresses, tokens, passwords and passkeys keep
    working. A service moves only when it passes the migration gate below; until then its
    source repository stays maintained.

## Migration gate (per service)

A service counts as moved, and its old installation and repository may be retired, only when
a written migration plan for that service shows each point, tested with synthetic data and
rehearsed once on the test machine:

1. **Credentials and authority.** Every user, agent and token maps to a principal; each
   imported token keeps exactly its old expiry, revocation and reach (audience and scopes) and
   gains nothing in other domains. Old roles map to grants with the same allow and deny
   results, checked by compatibility tests; name collisions are resolved in the plan.
2. **Passkeys.** Credential ids, public keys, sign counters and user handles move unchanged.
   MVD keeps serving the original origin for each relying party ID, so the browser still
   offers the passkey; a change of RP ID needs a separate enrolment step.
3. **Passwords and sessions.** Password hashes move with their parameters. Session continuity
   per origin is decided explicitly (cookie name, domain, path, flags, signing keys), or the
   plan states that people sign in once more.
4. **OAuth.** Client registrations, exact redirect URIs, authorization-server metadata,
   resource audiences, signing keys and live grants keep working for existing MCP clients.
5. **Legacy interfaces.** Old host names and API paths (for example the hub's `/v0`) are
   served by compatibility handlers with the same methods, formats, headers, streaming and
   errors; redirects only where a client is known to follow them. Routing and certificates for
   the old names stay in place.
6. **Deliveries.** Webhook callback paths, subscriptions, signing secrets, queues, retries and
   de-duplication move without loss or double effects; one side owns delivery at any moment.
7. **Data and rollback.** Cutover is a consistent snapshot with a short write freeze, followed
   by a reconciliation check. Rollback covers data written after cutover (exported back, or
   replayed into the old service) within a stated window, and is rehearsed before cutover.
   Only after that window may the old service be switched off.

## Consequences

- One CI, one changelog, one version. A bad change can affect every domain, so the boundary
  test, the permission tests and the audit tests are required checks.
- The hub must be the most reliable part, because sign-in and messages depend on it; it moves
  last, with backups and monitoring in place first.
- The source repositories are archived with a pointer once MVD has taken over their work.
  vibesynergy, runsynergy, slurp-garmin-mcp, share-gpt, design-system, one-ops and
  handbook-copy stay separate; MVD shows only their health and repository.
- To do in the skeleton change: remove the old `led` package, the internal Unix-socket protocol
  and the empty module stubs (they remain in the git history), and add the `mvd` layout and
  boundary test described in AGENTS.md.
