# MegaVibe Dashboard (MVD)

**Eén dashboard voor het hele estate, voor mensen en AI-agents.** Een MegaVibe-project.

MVD brengt communicatie tussen mensen en agents, de estate wiki, login en geheimen,
monitoring, routes en machinediensten, en de AI-agents zelf samen in één app, met één login,
één rechtenmodel en één uiterlijk. Het vervangt het Luxor Estate Dashboard (LED) en neemt de
hub, de Secrets Service, Laddy en Argos op.

[Read in English](README.md)

## Status

Vroege ontwikkeling. Er draait nog niets in productie; bestaande diensten draaien door vanaf
hun eigen installatie, en hun repo's worden onderhouden, tot MVD ze een voor een via de
migratiepoort uit ADR 0001 overneemt.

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
- Werkregels: [AGENTS.md](AGENTS.md)
- Domeinen: [docs/domains](docs/domains/)
- Back-ups: [docs/backup.nl.md](docs/backup.nl.md)
- Eerder LED-ontwerp (geschiedenis): [docs/history/led](docs/history/led/README.md)

## Licentie

MIT, zie [LICENSE](LICENSE).
