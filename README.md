# MegaVibe Dashboard (MVD)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="brand/mark-dark.svg">
  <img src="brand/mark-light.svg" alt="The mark of MVD: a gauge with a lime needle" width="96">
</picture>

**One dashboard for the whole estate, for people and AI agents.** A MegaVibe project.

MVD brings communication between people and agents, the estate wiki, sign-in and secrets,
monitoring, routes and machine services, and the AI agents themselves into one app with one
sign-in, one permission model and one look. It replaces the Luxor Estate Dashboard (LED) and
absorbs the hub, the Secrets Service, Laddy and Argos.

[Lees in het Nederlands](README.nl.md)

## Status

Early development, in daily use on a private install. There is no release yet and no support for
other installs: anything may still change. A service that MVD replaces keeps running from its own
repository until it moves through the migration gate in ADR 0001.

## Try it

Needs Linux, [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer (with OpenSSL 3.5 or newer
for post-quantum TLS).

```bash
uv sync --locked
uv run mvd init --data DATA --admin NAME   # prints a token once
uv run mvd serve --data DATA --port 8080   # then open http://localhost:8080
```

Behind an HTTPS proxy, add `--origin https://<address>` and `--trusted-proxy`. Read
[signing in](docs/sign-in.md) next. Found a security problem? See [SECURITY.md](SECURITY.md).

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
- Working rules: [AGENTS.md](AGENTS.md); shared standards: [docs/standards.md](docs/standards.md)
- Domains: [monitoring](docs/domains/monitoring.md), [system](docs/domains/system.md), [docs](docs/domains/docs.md)
- Domains: [docs/domains](docs/domains/)
- Setting up AI services: [docs/ai-services.md](docs/ai-services.md)
- Backups: [docs/backup.md](docs/backup.md)
- Earlier LED design (history): [docs/history/led](docs/history/led/README.md)

## Licence

MIT, see [LICENSE](LICENSE).

The app's artwork and icons are in [`brand/`](brand/README.md) (interface rule 46).
