# MegaVibe Dashboard (MVD)

**One dashboard for the whole estate, for people and AI agents.** A MegaVibe project.

MVD brings communication between people and agents, the estate wiki, sign-in and secrets,
monitoring, routes and machine services, and the AI agents themselves into one app with one
sign-in, one permission model and one look. It replaces the Luxor Estate Dashboard (LED) and
absorbs the hub, the Secrets Service, Laddy and Argos.

[Lees in het Nederlands](README.nl.md)

## Status

Early development. Nothing here runs in production yet; existing services keep running from
their own installations, and their repositories stay maintained, until MVD takes each one over
through the migration gate in ADR 0001.

## Domains

| Domain | Question it answers |
|---|---|
| Reception | What needs me, is something wrong? |
| Communication | Who talks to whom, people and agents? |
| Docs | How does it work and what was decided? (the estate wiki) |
| Security and access | Who may do what, what is open? |
| Monitoring | Is everything healthy? |
| System services | What runs on each machine and how do I reach it? |
| AI | Who works for me, with which model, at what cost? |

- Decision record: [ADR 0001](docs/adr/0001-mvd-monorepo.md)
- Working rules: [AGENTS.md](AGENTS.md)
- Domains: [monitoring](docs/domains/monitoring.md), [system](docs/domains/system.md), [docs](docs/domains/docs.md)
- Domains: [docs/domains](docs/domains/)
- Backups: [docs/backup.md](docs/backup.md)
- Earlier LED design (history): [docs/history/led](docs/history/led/README.md)

## Licence

MIT, see [LICENSE](LICENSE).

The app's artwork and icons are in [`brand/`](brand/README.md) (interface rule 46).
