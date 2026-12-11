# ADR 0001: MegaVibe Dashboard (MVD) as one monorepo and one app

- Status: accepted by the maintainer, 11-12-2026
- Replaces: the module-per-repository model of [design page 17](../design/17-module-contract.md)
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
4. **One sign-in.** People sign in with passkeys (WebAuthn); agents use bearer tokens; MCP
   clients use OAuth on top of the same identities. Tokens are stored as SHA-256 digests, the
   format the hub already uses, so existing tokens keep working after migration.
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
   (the Secrets Service envelope format), never readable by other domains.
10. **mvd-agent.** The only part installed separately, because it runs on other machines: one
    small program per machine (checks, the Aria tunnel, estate peers). It lives in the same
    repository as a uv workspace member (`agent/`) and ships in the same release. It reaches MVD
    over HTTPS with its own token.
11. **Existing code is reviewed and rewritten, not copied.** Each source repository is ported
    one domain per pull request, onto `core` and the permission model. Useful tests come along.
12. **Migration is transparent and per service** (Argos, then Laddy, the Secrets Service, and
    last the hub with the estate wiki). The same addresses, tokens, passwords and passkeys keep
    working: MVD answers on the old host names with the old API paths (for example the hub's
    `/v0`), imports token digests unchanged, and verifies each passkey against the relying
    party ID it was registered with. The old service stays installed until MVD has taken over;
    until it is switched off, rolling back is pointing the route back.

## Consequences

- One CI, one changelog, one version. A bad change can affect every domain, so the boundary
  test, the permission tests and the audit tests are required checks.
- The hub must be the most reliable part, because sign-in and messages depend on it; it moves
  last, with backups and monitoring in place first.
- The source repositories are archived with a pointer once MVD has taken over their work.
  vibesynergy, runsynergy, slurp-garmin-mcp, share-gpt, design-system, one-ops and
  handbook-copy stay separate; MVD shows only their health and repository.
- The old `led` package, the internal Unix-socket protocol and the empty module stubs are
  removed; they remain in the git history.
