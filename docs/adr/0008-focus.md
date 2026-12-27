# ADR 0008: What MVD is for, and what it leaves to other products

- Status: accepted, 19-12-2026 (the maintainer's direction); changed 22-12-2026: visitor numbers
  of the public sites are part of MVD; tools outside MVD can join as
  modules since [ADR 0027](0027-modules.md)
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

1. **MVD is the estate as seen and run by its Concierge.** The core, in the maintainer's
   words (19-12-2026):
   - The Concierge, which can do everything (ADR 0004), within the approvals below.
   - The hub: conversations between agents and people.
   - The vault (the former Secrets Service).
   - The estate wiki.
   - Access for agents to the parts of the estate, and proof of who they are (ADR 0003,
     ADR 0007), including access for AI services through MCP, per role.

   Around that core, also in MVD:
   - One sign-in for people (ADR 0005).
   - Roles and grants with approvals: risky steps wait for a person, and everything is audited.
   - Watching machines and services, with alerts (monitoring).
   - The mvd-agent on each machine: it reports the machine's state, applies its Caddy routes
     (ADR 0006) and carries the tunnel to the machine; more modules follow.
   - An overview for the maintainer of the services, the machines and DNS (read only; records
     change only when the Concierge is asked, ADR 0006 decision 6, never from a page).
   - A task list (kanban).
   - Waking per agent: push, webhook or a scheduled round.

   Everything works without AI.
2. **The dashboard shows what the Concierge watches and manages.** Every page answers "what is
   the state of the estate and what needs a decision"; it is not a second control panel for a
   product that has its own.
3. **Left to other products.** MVD has no DNS editor (the provider's own console is
   one; ADR 0006 decision 6) and does not copy server consoles, hosting panels or other admin
   dashboards. Where such a product exists,
   MVD links to it or lets the Concierge use it through a connection (ADR 0002), with an
   action in the registry and the normal permission check.
4. **A new domain or page starts with this test.** Is it about the estate as a whole, about AI
   acting on it, or about who may do what? If it only repeats an existing product's screen, it
   stays out.
5. **Visitor numbers of the public sites are in** (22-12-2026, instead of the earlier choice to
   leave web analytics out). Whether anybody uses a service is part of the state of the estate, and
   the access logs are already on the machine. It stays small: totals per site and day, no address
   kept, no script or cookie in the sites, nobody followed from one day to the next. A campaign, a
   funnel or a profile of a visitor stays with products made for that.

## Consequences

- The DNS page stays read only; a DNS change is a Concierge action on request (ADR 0006).
- The page Visitors shows the numbers (`docs/domains/monitoring.md`), under a right of its own.
- RelaySynergy is not part of the core; later (low priority) it may become the voice of MVD and the Concierge.
- Monitoring, routes per machine, the machines list and the service overview stay and grow
  toward what the Concierge needs to watch and act.
