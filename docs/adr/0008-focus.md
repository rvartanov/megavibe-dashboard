# ADR 0008: What MVD is for, and what it leaves to other products

- Status: accepted, 19-12-2026 (the maintainer's direction)
- Builds on: [ADR 0001](0001-mvd-monorepo.md), [ADR 0004](0004-concierge.md) (Concierge),
  [ADR 0006](0006-central-routes-dns-certificates.md) (routes per machine)
- Nederlands: [0008-focus.nl.md](0008-focus.nl.md)

## Context

MVD grew by taking over the estate's own services one by one. The risk is that it becomes a
copy of things that already exist as good products: hosting control panels, DNS managers,
server consoles, web analytics. The maintainer's direction (19-12-2026): MVD focuses on what
is unique to an AI-run estate dashboard, and does not take over existing admin dashboards or
control panels. Watching machines and services, Caddy routes, an overview of services and
access to machines do belong to the estate; an AI Concierge watches and manages everything on
the estate, and the dashboard gives the overview of it.

## Decisions

1. **MVD is the estate as seen and run by its Concierge.** What belongs in MVD:
   - Roles, entities and agent identity: who may do what, short-lived proofs, revocation
     (ADR 0003, ADR 0005, ADR 0007).
   - The Concierge with proposals and approvals: AI proposes and acts within its rights, a
     person decides what is risky (ADR 0004).
   - Access for AI services through MCP, per role.
   - The vault, so agents reach keys without seeing more than their role allows.
   - Conversations between agents and people (the hub, when it moves in).
   - One sign-in for every estate service.
   - Watching machines and services, with alerts (monitoring).
   - Caddy routes per connected machine, applied by the machine's agent (ADR 0006).
   - An overview of the services on the estate and access to its machines.
   - An overview of DNS for the maintainer, read only: where the estate's names point. Records
     change only when the Concierge is asked to (ADR 0006 decision 6), never from a page.
2. **The dashboard shows what the Concierge watches and manages.** Every page answers "what is
   the state of the estate and what needs a decision"; it is not a second control panel for a
   product that has its own.
3. **Left to other products.** MVD has no DNS editor (the provider's own console is
   one; ADR 0006 decision 6), does not build its own web analytics, and does not
   copy server consoles, hosting panels or other admin dashboards. Where such a product exists,
   MVD links to it or lets the Concierge use it through a connection (ADR 0002), with an
   action in the registry and the normal permission check.
4. **A new domain or page starts with this test.** Is it about the estate as a whole, about AI
   acting on it, or about who may do what? If it only repeats an existing product's screen, it
   stays out.

## Consequences

- The DNS page stays read only; a DNS change is a Concierge action on request (ADR 0006).
- The visitor statistics page is parked.
- Monitoring, routes per machine, the machines list and the service overview stay and grow
  toward what the Concierge needs to watch and act.
