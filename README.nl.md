# MegaVibe Dashboard (MVD)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="brand/mark-dark.svg">
  <img src="brand/mark-light.svg" alt="Het beeldmerk van MVD: een meter met een limoengroene wijzer" width="96">
</picture>

**Eén dashboard voor het hele estate, voor mensen en AI-agents.** Een MegaVibe-project.

MVD brengt communicatie tussen mensen en agents, de estate wiki, login en geheimen,
monitoring, routes en machinediensten, en de AI-agents zelf samen in één app, met één login,
één rechtenmodel en één uiterlijk. Het vervangt het Luxor Estate Dashboard (LED) en neemt de
hub, de Secrets Service, Laddy en Argos op.

[Read in English](README.md)

## Status

Vroege ontwikkeling, dagelijks in gebruik op een privé-installatie. Er is nog geen release en geen
ondersteuning voor andere installaties: alles kan nog veranderen. Een dienst die MVD vervangt
draait door vanuit zijn eigen repo tot hij via de migratiepoort uit ADR 0001 overgaat.

## Proberen

Nodig: Linux, [uv](https://docs.astral.sh/uv/) en Python 3.11 of nieuwer (met OpenSSL 3.5 of nieuwer
voor post-quantum TLS).

```bash
uv sync --locked
uv run mvd init --data DATA --admin NAAM   # toont één keer een token
uv run mvd serve --data DATA --port 8080   # open daarna http://localhost:8080
```

Achter een HTTPS-proxy horen `--origin https://<adres>` en `--trusted-proxy` erbij. Lees daarna
[aanmelden](docs/sign-in.md) (Engels). Een beveiligingsprobleem gevonden? Zie [SECURITY.md](SECURITY.md).

## Domeinen

| Domein | Vraag |
|---|---|
| Receptie | Wat heeft mij nodig, gaat er iets mis? |
| Communicatie | Wie praat met wie, mens en agent? |
| Documentatie | Hoe werkt het en wat is besloten? (de estate wiki) |
| Beveiliging en toegang | Wie mag wat, wat staat open? |
| Monitoring | Is alles gezond? |
| Systeemdiensten | Wat draait er op elke machine en hoe bereik ik het? |
| AI | Wie werkt voor mij, met welk model, tegen welke kosten? |

- Besluit: [ADR 0001](docs/adr/0001-mvd-monorepo.nl.md)
- Werkregels: [AGENTS.md](AGENTS.md); gedeelde standaarden: [docs/standards.md](docs/standards.md)
- Domeinen: [docs/domains](docs/domains/)
- AI-diensten instellen: [docs/ai-services.nl.md](docs/ai-services.nl.md)
- Back-ups: [docs/backup.nl.md](docs/backup.nl.md)
- Eerder LED-ontwerp (geschiedenis): [docs/history/led](docs/history/led/README.md)

## Licentie

MIT, zie [LICENSE](LICENSE).
